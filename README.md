# CtrlTranslate

[![Windows CI](https://github.com/techdou/CtrlTranslate/actions/workflows/tests.yml/badge.svg)](https://github.com/techdou/CtrlTranslate/actions/workflows/tests.yml)
[![GitHub Release](https://img.shields.io/github/v/release/techdou/CtrlTranslate)](https://github.com/techdou/CtrlTranslate/releases/latest)
[![License MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

CtrlTranslate 是 Windows 桌面翻译工具。选中网页或文献中的文字，双击 **Ctrl** 即可查看译文。遇到扫描件或图片，按 **Alt+Q** 框选，松手后自动识别并翻译。

[产品主页](https://techdou.github.io/CtrlTranslate/) · [下载安装包与便携版](https://github.com/techdou/CtrlTranslate/releases/latest) · [反馈问题](https://github.com/techdou/CtrlTranslate/issues)

## 下载与首次使用

支持 Windows 10/11 x64。

1. 从 [GitHub Releases](https://github.com/techdou/CtrlTranslate/releases/latest) 获取 `CtrlTranslate-Setup-*.exe` 安装包，或下载 `CtrlTranslate-Portable-*.zip`，解压整个目录后运行 `CtrlTranslate.exe`。
2. 在 Windows 系统托盘找到 CtrlTranslate，右键打开「设置 → 翻译服务」。
3. 选择 OpenAI 兼容服务，填写 API Key 后点「测试连接」。模型、地址和备用服务在「进阶设置」中。截图识别需要在「触发与取词」选择支持图片输入的模型。

![CtrlTranslate 浅色翻译弹窗，显示译文和术语](assets/screenshots/popup_light_done.png)

## 操作

| 操作 | 默认入口 |
| --- | --- |
| 划词翻译 | 选中文字并双击 **Ctrl** |
| 截图翻译 | **Alt+Q** 后拖动框选，松手提交，右键或 **Esc** 取消 |
| 术语解释 | 选中文字后按 **Alt+E**，也可以从托盘打开术语截图解释 |
| 收起弹窗 | 点击弹窗外或右上角 **×**。点图钉可以保留弹窗 |
| 收藏与回看 | 在术语旁点星号。托盘的「历史与生词本」可搜索、回看、导出 CSV |

快捷键、模型、文本模式和外观都能在设置中修改。「弹窗外观」支持衬线体、无衬线体和字号的中英实时预览。学习模式会在译文之后附上术语，简洁模式只显示译文。弹窗也支持复制、重试和朗读。截图识别完成后，重试只发送识别出的文字。

在「设置 → 翻译服务」可开启「模型思考」，默认关闭。这个设置用于划词翻译、截图识别后的文本翻译和术语解释，对主、备用服务分别生效。DeepSeek 官方 Flash/Pro 可选低、高、最高档。部分通义千问、OpenAI GPT 和 Gemini 2.5 Flash-Lite 支持低、高档。部分智谱 GLM、硅基流动和 OpenRouter 模型支持开关。自定义网关及其他模型使用服务商的默认行为。

DeepSeek 官方旧配置中的 `deepseek-chat` 和 `deepseek-reasoner` 会自动改用 `deepseek-flash`，思考由新开关控制。

## 数据与网络

- 应用配置、历史、生词本和缓存位于 `%USERPROFILE%\.ctrltrans\`。API Key 保存在本机配置中。分享排障材料前，请移除 API Key、WebDAV 凭据和历史内容。关闭「保存历史」后也会暂停记录翻译缓存。
- 选中文字或截图会发送给你配置的翻译服务。启用备用服务时，主服务失败后可能向备用服务发送同一文本。使用在线朗读时，文本会发送给所选语音服务。
- 可以手动将历史和生词本备份到自己的 WebDAV 地址。恢复会合并记录，重复项会跳过。
- 优先通过 Windows 界面自动化读取选区。模拟复制作为备用取词方式，支持恢复 Unicode 文本、常用位图和文件列表等标准剪贴板格式。

## 常见问题

- **快捷键无反应**。检查托盘里的划词开关和相关快捷键。如果目标程序以管理员身份运行，Windows 可能限制普通权限程序读取其选区。
- **截图识别出错**。确认识别模型支持图片输入。截图识别使用「翻译服务」中的地址和 API Key。
- **打开程序找不到窗口**。点 Windows 托盘的展开箭头，或再次启动 CtrlTranslate 唤出设置。

## 从源码运行

使用 Python 3.13，在 Windows PowerShell 中执行：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

运行测试：

```powershell
.\.venv\Scripts\python.exe -m pip install pytest
$env:QT_QPA_PLATFORM = 'offscreen'
.\.venv\Scripts\python.exe -m pytest tests/ -q
```

| 路径 | 用途 |
| --- | --- |
| `app/` | 翻译、取词、快捷键、数据和桌面界面 |
| `assets/` | SVG 标志母版、应用图标与公开截图 |
| `installer/` | Inno Setup 安装器脚本 |
| `scripts/` 和 `tests/` | 构建验证、开发辅助和回归测试 |
| `site/` | GitHub Pages 的静态站点 |

## 构建与发布

修改 `assets/ctrltranslate-logo.svg` 后，运行 `.\.venv\Scripts\python.exe scripts/gen_icon.py`，同步更新应用、安装器和网站使用的图标。

在 `.venv` 中安装 PyInstaller 后运行 `.\build.bat`。主程序位于 `dist/CtrlTranslate/`。将 Inno Setup 的 `ISCC.exe` 加入 `PATH` 后，脚本还会在 `dist/installer/` 生成安装包。

GitHub Actions 在 main 更新和拉取请求上运行 Windows 测试，并验证打包程序可以启动。推送与 `app/__init__.py` 版本相符的标签后，发版流程会再跑一轮测试，将安装包和便携版发布到该标签的 Release。修改 `site/` 会触发 GitHub Pages 部署。

各版本的变化见 [发布记录](https://github.com/techdou/CtrlTranslate/releases)。

如发行资产带签名，Windows 的「数字签名」属性可查看签发者。发版工作流支持启用 SignPath 签名。

## 许可证

[MIT](LICENSE) · [Lucide 与 Feather 图标许可](assets/lucide-LICENSE.txt)
