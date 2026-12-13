# MCL · MineCraftLauncher

一个轻量的 Minecraft 启动器（Windows / Python 3.9+），面向低配机器：单文件 exe、启动快、内存占用低，交互与信息密度对齐 PCL2。

**当前版本：正式版 1.0.01.00-Beta_version2（构建 233）**

## 功能

- **版本下载**：正式版 / 预览版 / 远古版 / 愚人节版，自动补全 library、assets、日志配置
- **加载器安装**：Fabric / Quilt / Forge / NeoForge / OptiFine，自动匹配游戏版本
- **内容下载**：模组 / 整合包 / 数据包 / 资源包 / 光影，CurseForge + Modrinth 双源
  - 关键词全文搜索，中文同义词自动映射（如"光影"→shader、"X光"→xray）
  - 一律按总下载量降序（与 PCL2 一致），山寨包不会压过正版
  - 卡片封面图、详情页项目图标与截图
  - CurseForge 走免密钥镜像通道，不需要申请 API Key
- **Java 自动分配**：按版本所需主版本挑选本机 JDK，缺什么提示下什么
- **内存自动分配**：按物理内存推荐
- **登录**：离线 / 微软正版 / LittleSkin 第三方
- **版本隔离**：每个版本独立 `versions/<id>` 目录，互不污染

## 运行（源码）

```bash
pip install Pillow
python mcl_entry.py
```

`Pillow` 只用于解码项目图标（含 WebP），不装也能跑，只是内容页不显示封面图。

## 打包成单文件 exe

```bash
pip install pyinstaller
pyinstaller --noconfirm --clean --onefile --noconsole --name MCL --icon MCL.ico ^
  --hidden-import PIL.Image --hidden-import PIL.ImageTk --hidden-import PIL._imaging ^
  --hidden-import PIL.WebPImagePlugin --hidden-import PIL.JpegImagePlugin ^
  --hidden-import PIL.PngImagePlugin --hidden-import encodings.idna ^
  mcl_entry.py
```

`encodings.idna` 必须显式带上，否则打包版下载 Mojang 版本清单会报 `unknown encoding: idna`。

## 目录

```
mcl_entry.py          程序入口
mcl_launcher/
  main.py             启动参数、日志、单实例
  ui.py               全部界面（启动页、版本列表、内容页、设置、详情页）
  config.py           配置读写
  paths.py            目录解析（exe 同目录或 --root 指定）
  net.py              下载、断点续传、校验、镜像回退
  manifest.py         版本清单拉取与分栏
  install.py          版本 / 加载器安装
  launch.py           启动游戏进程
  java.py             JDK 扫描与匹配
  auth.py             离线 / 微软 / LittleSkin 登录
  content.py          CurseForge + Modrinth 搜索、详情、文件列表
  selftest.py         自检
make_icon.py          生成 MCL.ico
MCL.ico               程序图标
```

## 说明

- 启动器本体不附带任何 Minecraft 资源，全部在首次运行时按需下载
- 运行数据（`config.json`、`logs/`、游戏目录）在 exe 同目录下，源码仓库里不含这些

免费发布，欢迎使用。
