# OpenMoon · Linux x86_64

在图形桌面运行 `./run.sh`。需要 Python 3.10+、venv 和 pip，首次启动联网安装依赖（优先使用 uv）。在工作台设置中填写自己的模型服务地址、模型及 API Key。请勿分享运行后的用户数据目录。

- `bin/openmoon`：Rust iced/wgpu 客户端。预编译版需要 glibc 2.44+。系统不兼容时脚本使用 Cargo 从 `native/` 在缓存目录重新构建，需要支持 2024 edition 的 Rust 工具链、链接器及依赖下载。需要可用的图形驱动和中文字体。
- `src/openmoon`：Python 本地工作台服务，仅监听本机回环地址。
- 用户数据默认在 `~/.local/share/openmoon/`，可用 `OPENMOON_ROOT` 指定；`skills/` 用于用户自行安装技能。未附带私人技能库。配置、记忆、会话与工作区不写入安装目录。
- 依赖缓存默认在 `~/.cache/openmoon/`，原生窗口偏好在 `~/.config/openmoon/native.json`。
