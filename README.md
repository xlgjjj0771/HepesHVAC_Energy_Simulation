# HepesHVAC

**空调冷源能耗仿真软件**，用于配置冷源系统、导入建筑负荷并运行能耗仿真，支持结果查看以及 Excel、PDF 报告导出。

## 功能概览

- 管理工程、系统参数和冷热源设备配置。
- 导入建筑负荷数据，并使用随附的负荷生成工具生成测试负荷。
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
