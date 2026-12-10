# 安装与账号配置

## 本机运行

适用 Windows。建议 Python 3.10 或 3.11，并加入 PATH。下载的是包含预构建前端的 ZIP 时，日常安装不依赖 Node.js。开发构建使用 Node.js 22。

```powershell
python scripts/workbench.py doctor
python assets/workbench/scripts/install.py
python assets/workbench/scripts/start.py
```

也可以双击 `assets/workbench` 下的「安装工作台.cmd」和「启动工作台.cmd」。启动器会打开本机 8765 端口并带入初始设置码。用自己的密码注册。合适的宿主 Agent 需要实际能访问本机文件和终端，浏览器连接需要单独核实。

可选本地转写。先安装 FFmpeg 并加到 PATH，再执行 `python assets/workbench/scripts/install.py --with-asr`。下载语音识别模型按工作台提示操作。用现成字幕或粘贴文稿可直接进入研读。

## 首次配置

1. 左侧进入「我的」，设置内容方向和发现关键词。跨行业用户按自己的创作方向填写。
2. 需要抖音数据时，在「我的」填自己的 TikHub API 密钥，按账号实际单价确认费用和预算。需要模型分析与 GitHub 中文内容时，同样配置自己的 DeepSeek。
3. 收藏走 [本机浏览器配对](browser-adapters.md)。评论等开放平台能力走用户自己安装的抖音开放平台 CLI，由用户扫码授权。
4. 数据复盘在「账号数据复盘」导入自己的平台导出表。先核对导入识别结果及统计区间，再看作品明细和排序。
5. 需要从手机访问时，在「手机与设备」按实际网络配置连接。临时扫码连接会创建可经互联网访问的地址，使用本机创建的工作台密码登录。按需关闭，远程登录被限制修改账号连接和密钥。已有 Tailscale 的用户可填写自己配置的私有 HTTPS 地址。

先用 `/api/health` 核对实例，再看本机初始页面。默认从空数据开始。遇到端口占用时保留现有实例运行并核对其身份。导出、备份和替换版本按当前工作台提供的入口操作。

