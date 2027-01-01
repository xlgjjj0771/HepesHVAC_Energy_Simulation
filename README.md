# HepesHVAC

**空调冷源能耗仿真软件**，用于配置冷源系统、导入建筑负荷并运行能耗仿真，支持结果查看以及 Excel、PDF 报告导出。

## 功能概览

- 管理工程、系统参数和冷热源设备配置。
- 导入建筑负荷数据，并使用随附的负荷生成工具生成测试负荷。 仿真时间轴与具体年份解耦，兼容平年8760小时与闰年8784小时；显式日期保留用于报告，实际负荷和气象、时段时长及设备/控制参数不变时，仅年份变化可复用结果。
- 执行冷源系统运行仿真，查看运行指标和逐时段结果。
- 导出运行分析 Excel、PDF 报告及相关工程数据。
- 提供湿空气焓湿计算和风管、水管水力计算工具。

## 运行环境

- Windows 10/11 64 位。
- 推荐使用 Python 3.11 64 位进行开发和打包。
- Python 依赖见根目录 `requirements.txt`；其中包含计算引擎依赖及应用、报告和打包所需依赖。

## 安装依赖

在仓库根目录打开 PowerShell：

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

## 从源码运行

```powershell
python -m app.main
```

启动后在登录窗口登录。示例工程位于 `projects/示例工程`，可在应用中打开该工程体验工作流程。

## Agent 操作

桌面点击、登录和查看图表使用 Agent 所在客户端的 Windows 桌面控制工具。本仓库另提供本地 stdio MCP 服务，用于工程读写、负荷导入、校验、仿真和报告导出。两种通道可同时连接到同一个 Agent。

安装依赖后，将以下服务加入支持 MCP 的客户端配置（把路径改成实际安装路径）：

```json
{
  "mcpServers": {
    "hepes-hvac": {
      "command": "C:\\path\\to\\HepesHVAC\\.venv\\Scripts\\python.exe",
      "args": ["-m", "app.mcp_server"],
      "cwd": "C:\\path\\to\\HepesHVAC"
    }
  }
}
```

服务使用本机文件路径，不开放网络端口。仿真工具会运行较长时间；遇到需要人工决定的 C 级模型时会停止，不会自动降级。使用 MCP 修改已在桌面程序中打开的工程后，请在桌面程序中重新打开工程，避免旧的内存配置覆盖磁盘文件。

## 打包 Windows 版本

在已安装上述依赖的环境中，从仓库根目录执行：

```powershell
python -m PyInstaller --noconfirm tools/HepesHVAC.spec
```

打包产物位于 `dist/HepesHVAC/`。本项目使用 onedir 发布方式，分发时请保留并复制整个目录，不要只复制 `HepesHVAC.exe`。

## 主要目录

| 路径 | 用途 |
| --- | --- |
| `app/` | 桌面应用、界面和业务逻辑 |
| `LionOPT_Engine_V11.14.12/` | 冷源系统计算引擎及其依赖清单 |
| `projects/` | 工程数据；包含示例工程 |
| `templates/` | 工程模板和相关资源 |
| `building_load_generator_v2_16/` | 建筑负荷生成工具 |
| `Hydraulic_Calculation_1.0/` | 水力计算工具 |
| `Psychrometric_Calculation*_1.0/` | 湿空气焓湿计算工具 |
| `tools/HepesHVAC.spec` | PyInstaller 打包配置 |
| `requirements.txt` | Python 运行和打包依赖 |

## 相关文档

- [简要操作手册](简要操作手册.pdf)
- [版本更新记录](版本更新记录.md)

## 许可证

本项目源码采用 [MIT License](LICENSE)。随附第三方组件仍适用各自的许可证。
