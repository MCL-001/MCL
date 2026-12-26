# -*- coding: utf-8 -*-
"""MCL 启动器 - 玩家皮肤头像

按登录方式取皮肤头：
- 正版(微软)：用 UUID 查 Mojang 会话档案，取 textures.SKIN 皮肤
- LittleSkin/第三方：先查 Yggdrasil 会话档案，失败再回退传统 /skin/{名字}.png
- 离线：不联网，按名字哈希在内置史蒂夫 / 艾利克斯两张默认皮肤里二选一
"""
import base64
import hashlib
import io
import json
import logging
import urllib.parse

from . import net

log = logging.getLogger("mcl.skin")

# 内置默认皮肤（64×64 PNG，取自原版客户端 player/wide 目录）
_STEVE_B64 = "iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAMAAACdt4HsAAAAdVBMVEUAAAD///+3g2sAzMyzeV4KvLyqclkAr68ApKSbY0mUYD4ElZWPXj6QWT8FiIiBUzkAf38Denp2SzNVVVV3QjVSPYlqQDBKSkpGOqUAaGhBNZs/Pz86MYk3Nzc/KhVJJRAoKCg0JRIzJBFCHQorHg0mGgokGAjoejraAAAAAXRSTlMAQObYZgAAAtFJREFUeNrtlm132jAMhelKFWuOHdr1hYYkZcbz//+Ju5LjsXRwEujHcSNsOefc50gmEK+KYgyIEJtRq0sVw4AQwBN0DQBmudyTyl0OgDvgcz0g5iZcbuFyQAggxGFoXAO5+nKA7AFUN/m6GAB3BCM29QfU1MuN4kwyDhAIWASZgmZxye7HlEJAwC9XEhxikPvDot6jDLz+tib+qeshBC0D1FmAVpxiZFqviYjVldvQRuYB+vhxorsX4pc7Suz0VkgKCku+/5AYInp9JWIoaf0pCSTOAlJMjuvmu6s/np8PSJqaHW4KIC4BNA5+FuPh44Dv32HBTh7HX9DCX2UH9f1+X9b3xMDSfTeq3K+qyjARnQTs933/B8AO4pMAAvxsBbOABwDmKzjfgpEWPlfQtl273W47TG2L2UKVIWYyVc4NRlgrZJg2kCyOgO4I2ELWe1tVlgij5pDa1Q/A+/sG6REwGtsC8I+P3sAiA3IlWAm1G6sALE4DEI9QMUluxIXPZtQ7JPMEIG0IoYPE5I0C/AiwAmFmJ5cKi2kFCLgVJGV7YxQwtqAFERETY4CboCkAKrOHrJSNbSi5LJkyQgGII6CdAiw8Xso2xkquACMAlTYyqaBTo2CQQdZbhNEiNEMCv2diBUBTwNtbN+pNBZcyYLQiccPvCYBCmAD6HVw/xLqTdJe/DNTjYZMEHSHZZgBnAP8N6PudGHc9hBEA7Wnbep/3BSyMTPDmLVDE6qb/Ug9ZlYEqJKubbvqk2ZetvJOIiCW/5sChAMdEX6jgoSLoKxUYx4taKOeFti0v3Q1UXu2ieUBxdgBB+jpXgo7LAJ0A2iPAZjNiaQUFgKycB4rG/4OiI/DcecGJWC6Vm68AZkgrkJxhzUeDrMtagASgdqUwLd9ESABOASqdFjxE5UlABmnvap8BnDsvFL/YZwCnzwsK4ALgGcCJ8wLnTUCQTP/8Hn4DsAh5tPm8HxQAAAAASUVORK5CYII="
_ALEX_B64 = "iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAMAAACdt4HsAAAAZlBMVEUAAAD////v2r/r0LDvu7HfxKLUt4/zqFiUyJKMvorrmD+GuYTljT97snjegS5xq26UlmuAglpvb29lZWV8Vz51UDhYWFhyTjZPT09sRi5kQSwjYiQrVChcOyc/Pz82NjYYOBYoKCgm8xoJAAAAAXRSTlMAQObYZgAAAxBJREFUeNrtlm1z4iAUhd2wJF64JFqzeWvV9v//yT0H8lKdThPdj9snAYnjebjijLCbUKclLlVX4nZu9ygOlCWSzwuKguFUidOHBVqmmdErR49XUAB0yaOPCzitU3U2L+F4QuCwCAqDtTbPIXm8AtTPdbTWAGs3B1k4p6ZAcatChA7vs+mGmWNSYxd71qFoLr65ZfWn6dRaxh0aC6Jmg6AoGI0GkxkTDRonj5b1xVRNU5tfr1n2+ssgREMMo5J1Aae2xmQTVuc1KWFaF6grdcz//p1lxthCi9KVLABtwyJqmefWjA7DdURcS+dwKwRbqMD1+vExPYtXVcSrkfl9wFm+FHx8XK+LwJclDFV1BvcCk+/u4QdvKzjmNDAP1ivgB28qONo8V9VR8H0FXiQMbT0MQ1V5IMAfjbX5sVoIXibG0SwYQhj6uu4HcD4Pg4Qg/pAZk0VBmOJQM+x5s5sFbd+3yNctBBxBEHw4ZMgzzSeRvez3gpZ6QbdUUDOKfN3TBAEyAgPyEKEhzOt4xyzoGYelheCMhkxMMAtBnHEPTMJGMJgFTdMMPeJDA06nBjUzEPZePC0cU5EljGEcg1lwQqg5MZxAiJMyBEHga6AiGzEpvwhi8OVEmkvXXRBCRCqGpAoiiMu9APcsYKgZw13TdO/v729cf6kkvOEBDl7VJOA63FaA0Bhu2KoQqjck4XnjGK/kfcmjhs+CjqmXE+MUdeJD8F7iFbyQgLGMeWuTYRFcL5cO3x9lXK5XNGFu+AMG7/kgiWUJxl/hhw2MeyRRfcrA3QEesHsKbqz/ROFuHg+R48jhsKGC3Q//N9zubzZbJyLTn8hTBw6nIrl5QHC+2+4LZQUPCj5XUMgDFQykbtN2HwR4dTKjGwV1C/oelXgvFKQTAq4tgr7t65F2GM8D7NH2sipIxwR8A/SgP37N/PfwpYBZHjuIJWbG7la4Py906TwwY1YFcZtbzgtN2gkX1itg6tN54UZgzLqAoe7TecEas72C+/MCgWD7GtyfFwji1s6G9V8hnRfAdF7ggeC7Cv4CgUFWxnsD30sAAAAASUVORK5CYII="


def offline_uuid_bytes(name: str) -> bytes:
    """离线 UUID：md5("OfflinePlayer:"+名字)，并把版本位置成 v3、变体位置成 RFC 4122，
    和 Java 的 UUID.nameUUIDFromBytes 完全一致（游戏里离线账号用的就是这个）。"""
    d = bytearray(hashlib.md5(("OfflinePlayer:" + (name or "Steve")).encode("utf-8")).digest())
    d[6] = (d[6] & 0x0F) | 0x30
    d[8] = (d[8] & 0x3F) | 0x80
    return bytes(d)


def _uuid_bytes(acc: dict) -> bytes:
    """账号 UUID 的 16 字节形式：有 uuid 就用它，没有就按名字算离线 UUID。"""
    raw = str((acc or {}).get("uuid") or "").replace("-", "").strip()
    if len(raw) == 32:
        try:
            return bytes.fromhex(raw)
        except ValueError:
            pass
    return offline_uuid_bytes((acc or {}).get("name") or "Steve")


def pick_default_kind(acc) -> str:
    """默认皮肤是史蒂夫还是艾利克斯——照抄游戏原版 DefaultSkinHelper：

        shouldUseSlimModel(uuid) = (uuid.hashCode() & 1) == 1

    hashCode 是 Java 的 UUID.hashCode()（(int)(hilo>>32) ^ (int)hilo，hilo = msb ^ lsb）。
    以前这里拿 md5 原始字节的第 0 位去猜，和游戏选的模型经常不一致，
    结果启动器头像和游戏里的固定皮肤对不上（比如 Minecraft114514 游戏里是史蒂夫，
    启动器却显示艾利克斯）。
    """
    acc = acc or {}
    b = _uuid_bytes(acc)
    hilo = int.from_bytes(b[:8], "big") ^ int.from_bytes(b[8:], "big")
    slim = (((hilo >> 32) & 1) ^ (hilo & 1)) == 1
    return "alex" if slim else "steve"


def head_from_skin(raw: bytes):
    """从 64×64（或 64×32）皮肤 PNG 字节提取头部正面，返回 16×16 RGBA 图像。"""
    from PIL import Image

    im = Image.open(io.BytesIO(raw)).convert("RGBA")
    face = im.crop((8, 8, 16, 16))  # 脸部 8×8
    if im.height >= 64:
        hat = im.crop((40, 8, 48, 16))  # 帽子外层
        for y in range(8):
            for x in range(8):
                px = hat.getpixel((x, y))
                if px[3] > 0:
                    face.putpixel((x, y), px)
    return face.resize((16, 16), Image.NEAREST)


def _texture_url_from_profile(payload: dict):
    for prop in payload.get("properties") or []:
        if prop.get("name") != "textures":
            continue
        try:
            data = json.loads(base64.b64decode(prop["value"]).decode("utf-8"))
            return (data.get("textures", {}).get("SKIN", {}) or {}).get("url")
        except Exception as e:  # noqa: BLE001
            log.warning("解析皮肤纹理失败: %s", e)
    return None


def _ms_skin_url(uuid: str):
    if not uuid:
        return None
    try:
        data = net.get_json(
            f"https://sessionserver.mojang.com/session/minecraft/profile/{uuid}",
            timeout=10,
        )
        return _texture_url_from_profile(data)
    except Exception as e:  # noqa: BLE001
        log.warning("获取正版皮肤档案失败: %s", e)
        return None


def _ygg_skin_url(acc: dict):
    server = (acc.get("ygg") or {}).get("server") or ""
    uuid = acc.get("uuid", "")
    name = acc.get("name", "")
    # 标准 Yggdrasil 会话档案
    if server and uuid:
        try:
            url = server.rstrip("/") + f"/sessionserver/session/minecraft/profile/{uuid}"
            data = net.get_json(url, timeout=10)
            skin_url = _texture_url_from_profile(data)
            if skin_url:
                return skin_url
        except Exception as e:  # noqa: BLE001
            log.warning("Yggdrasil 会话档案取皮肤失败: %s", e)
    # 传统皮肤直链 /skin/{名字}.png（LittleSkin 等支持）
    if server and name:
        origin = urllib.parse.urlparse(server)
        return f"{origin.scheme}://{origin.netloc}/skin/{name}.png"
    return None


def load_head(acc: dict):
    """返回 16×16 RGBA 头部图像；在线皮肤取不到时回退默认皮肤。"""
    acc = acc or {}
    typ = acc.get("type", "offline")
    skin_url = None
    if typ == "ms":
        skin_url = _ms_skin_url(acc.get("uuid", ""))
    elif typ == "yggdrasil":
        skin_url = _ygg_skin_url(acc)

    if skin_url:
        try:
            raw = net.get_bytes(skin_url, timeout=15)
            return head_from_skin(raw)
        except Exception as e:  # noqa: BLE001
            log.warning("下载皮肤失败 %s: %s", skin_url, e)

    kind = pick_default_kind(acc)
    default = _ALEX_B64 if kind == "alex" else _STEVE_B64
    return head_from_skin(base64.b64decode(default))
