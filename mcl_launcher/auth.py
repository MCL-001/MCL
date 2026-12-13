# -*- coding: utf-8 -*-
"""MCL 启动器 - 登录认证：离线 / 微软正版 / LittleSkin(第三方 Yggdrasil)"""
import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request

from . import net

log = logging.getLogger("mcl.auth")

MS_AUTHORITY = "https://login.microsoftonline.com/consumers/oauth2/v2.0"
SCOPE = "XboxLive.signin offline_access"


class AuthError(Exception):
    """code 保存接口返回的机器可读错误码（如 authorization_pending），
    供设备码轮询区分「继续等待」和「真失败」。"""

    def __init__(self, msg, code=""):
        super().__init__(msg)
        self.code = code or ""


# ---------------------------------------------------------------- 离线
def offline_login(name: str) -> dict:
    from . import config
    name = (name or "").strip()
    if not name:
        raise AuthError("请输入玩家名称")
    return config.make_offline_account(name)


# ---------------------------------------------------------------- 微软正版(设备码流程)
def _post_form(url: str, data: dict):
    body = urllib.parse.urlencode(data).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={
        "User-Agent": net.UA,
        "Content-Type": "application/x-www-form-urlencoded",
    })
    try:
        with urllib.request.urlopen(req, timeout=30, context=net._ctx) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        code, desc, raw = "", "", ""
        try:
            raw = e.read().decode("utf-8", "ignore")
            err = json.loads(raw)
            if isinstance(err, dict):
                code = str(err.get("error") or "")
                desc = str(err.get("error_description") or "")
        except Exception:  # noqa: BLE001
            err = {}
        if not desc and not code:
            desc = raw[:300]
        raise AuthError(f"微软接口错误 {e.code}: {code} {desc}".strip(), code=code)
    except urllib.error.URLError as e:
        raise AuthError(f"无法连接微软登录服务器（网络问题）：{e.reason}")


def _post_json(url: str, payload: dict):
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers={
        "User-Agent": net.UA,
        "Content-Type": "application/json",
        "Accept": "application/json",
    })
    try:
        with urllib.request.urlopen(req, timeout=30, context=net._ctx) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "ignore")
        try:
            err = json.loads(body)
        except Exception:  # noqa: BLE001
            err = {"error": body[:300]}
        raise AuthError(f"微软接口错误 {e.code}: {err}")


def ms_device_code(client_id: str) -> dict:
    data = _post_form(f"{MS_AUTHORITY}/devicecode", {
        "client_id": client_id, "scope": SCOPE,
    })
    return data


def ms_poll_token(client_id: str, device_code: str, interval: int = 5,
                  timeout: int = 600, on_wait=None) -> dict:
    """轮询等待用户在浏览器完成登录。

    微软在「用户还没输完代码」时返回 400 AADSTS70016（error=authorization_pending），
    这是正常等待状态，必须继续轮询，不能当成失败。
    第一次请求立即发出（用户可能已经授权完），避免白等一个间隔。
    """
    PENDING = ("authorization_pending", "slow_down", "AADSTS70016")
    DEAD = ("authorization_declined", "expired_token", "bad_verification_code",
            "code_expired", "invalid_grant", "AADSTS70008", "AADSTS50199")
    start = time.time()
    wait = max(3, int(interval or 5))
    attempt = 0
    log.info("开始轮询微软授权，间隔 %ds，上限 %ds", wait, timeout)
    while time.time() - start < timeout:
        attempt += 1
        try:
            res = _post_form(f"{MS_AUTHORITY}/token", {
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                "client_id": client_id,
                "device_code": device_code,
            })
        except AuthError as e:
            code = getattr(e, "code", "") or ""
            text = str(e)
            if code in PENDING or any(k in text for k in PENDING):
                # 微软要求限速时加大间隔
                if code == "slow_down" or "slow_down" in text:
                    wait += 5
                    log.info("微软要求限速，轮询间隔调到 %ds", wait)
            elif code in DEAD or any(k in text for k in ("authorization_declined", "expired_token")):
                raise AuthError("登录已取消或已过期，请重新登录") from None
            else:
                raise
        else:
            if "access_token" in res:
                log.info("微软授权完成：用时 %.1fs，轮询 %d 次", time.time() - start, attempt)
                return res
        if on_wait:
            try:
                on_wait(time.time() - start, attempt)
            except Exception:  # noqa: BLE001
                pass
        time.sleep(wait)
    log.warning("微软授权超时：%.0fs / %d 次轮询", time.time() - start, attempt)
    raise AuthError("登录超时，请重新点击微软登录")


def _xbox_auth(rps_ticket: str):
    payload = {
        "Properties": {
            "AuthMethod": "RPS",
            "SiteName": "user.auth.xboxlive.com",
            "RpsTicket": "d=" + rps_ticket,
        },
        "RelyingParty": "http://auth.xboxlive.com",
        "TokenType": "JWT",
    }
    res = _post_json("https://user.auth.xboxlive.com/user/authenticate", payload)
    uhs = res.get("DisplayClaims", {}).get("xui", [{}])[0].get("uhs", "")
    return res.get("Token", ""), uhs


def _xsts_auth(xbox_token: str):
    payload = {
        "Properties": {"SandboxId": "RETAIL", "UserTokens": [xbox_token]},
        "RelyingParty": "rp://api.minecraftservices.com/",
        "TokenType": "JWT",
    }
    try:
        res = _post_json("https://xsts.auth.xboxlive.com/xsts/authorize", payload)
    except AuthError as e:
        raise AuthError(f"XSTS 授权失败(账号可能未拥有 Minecraft 或需要年龄验证): {e}")
    uhs = res.get("DisplayClaims", {}).get("xui", [{}])[0].get("uhs", "")
    return res.get("Token", ""), uhs


def _mc_login(xsts_token: str, uhs: str):
    payload = {"identityToken": f"XBL3.0 x={uhs};{xsts_token}"}
    res = _post_json("https://api.minecraftservices.com/authentication/login_with_xbox", payload)
    return res.get("access_token", "")


def _mc_profile(access_token: str):
    req = urllib.request.Request("https://api.minecraftservices.com/minecraft/profile",
                                 headers={"Authorization": f"Bearer {access_token}", "User-Agent": net.UA})
    try:
        with urllib.request.urlopen(req, timeout=30, context=net._ctx) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise AuthError(f"获取 Minecraft 档案失败(未购买 MC?): {e.code}")


def ms_complete(access_token: str) -> dict:
    t0 = time.time()
    xbox_token, uhs1 = _xbox_auth(access_token)
    t1 = time.time()
    xsts_token, uhs2 = _xsts_auth(xbox_token)
    t2 = time.time()
    uhs = uhs2 or uhs1
    mc_token = _mc_login(xsts_token, uhs)
    t3 = time.time()
    profile = _mc_profile(mc_token)
    t4 = time.time()
    log.info("微软登录链路耗时：Xbox %.2fs / XSTS %.2fs / MC令牌 %.2fs / 档案 %.2fs，合计 %.2fs",
             t1 - t0, t2 - t1, t3 - t2, t4 - t3, t4 - t0)
    return {
        "type": "ms",
        "name": profile.get("name", "Steve"),
        "uuid": profile.get("id", ""),
        "token": mc_token,
        "ms": {"accessToken": access_token, "xuid": uhs},
        "ygg": {},
    }


def ms_refresh(client_id: str, refresh_token: str) -> dict:
    """用 refresh_token 换取新的微软 access_token 并完成后续登录。"""
    res = _post_form(f"{MS_AUTHORITY}/token", {
        "grant_type": "refresh_token",
        "client_id": client_id,
        "refresh_token": refresh_token,
        "scope": SCOPE,
    })
    if "access_token" not in res:
        raise AuthError("刷新登录已失效，请重新登录")
    return ms_complete(res["access_token"])


# ---------------------------------------------------------------- LittleSkin / 第三方 Yggdrasil
def normalize_ygg_server(server: str) -> str:
    server = (server or "").strip().rstrip("/")
    if not server:
        raise AuthError("请输入第三方登录服务器地址")
    if not server.startswith("http://") and not server.startswith("https://"):
        server = "https://" + server
    if "/api/yggdrasil" not in server:
        server = server + "/api/yggdrasil"
    return server


def ygg_authenticate(server: str, username: str, password: str) -> dict:
    server = normalize_ygg_server(server)
    payload = {
        "agent": {"name": "Minecraft", "version": 1},
        "username": username,
        "password": password,
        "requestUser": False,
    }
    req = urllib.request.Request(server + "/authserver/authenticate",
                                 data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json", "User-Agent": net.UA})
    try:
        with urllib.request.urlopen(req, timeout=30, context=net._ctx) as r:
            res = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "ignore")
        try:
            err = json.loads(body)
        except Exception:  # noqa: BLE001
            err = {}
        raise AuthError(f"登录失败: {err.get('errorMessage', err.get('error', body[:200]))}")
    profile = res.get("selectedProfile")
    if not profile:
        raise AuthError("该账号没有可用游戏档案")
    return {
        "type": "yggdrasil",
        "name": profile.get("name", username),
        "uuid": profile.get("id", ""),
        "token": res.get("accessToken", ""),
        "ms": {},
        "ygg": {"server": server},
    }
