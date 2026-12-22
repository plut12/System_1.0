# 海工本地目录连接器

在 Windows 电脑安装带 Tk 的 Python 3.10 或更高版本。在工作台打开项目的「空间文件」，进入「本地目录」生成配对码并下载连接器。在存放资料的电脑上双击下载的 `haigong-directory-connector.pyz`。也可以用 `python haigong-directory-connector.pyz` 启动桌面窗口。

1. 填入网页显示的工作台地址和一次性配对码。连接本机开发服务可使用 `http://127.0.0.1:18000`，其他电脑上的服务使用部署方提供的 HTTPS 地址。
2. 点「选择目录」并在 Windows 文件夹选择器中确认要授权的项目根目录，再点「连接并开始同步」。
3. 回到项目查看设备和相对文件清单。选择一份资料用于项目后，连接器读取该版本并上传。项目正式交付后，打开资源管理器即可查看写回的文件。
4. 在桌面窗口可停止或重新启动后台同步。关闭网页或设置窗口后，已启动的后台进程继续运行。系统重新登录后可重新打开窗口，点击「启动后台同步」。在工作台中解除绑定会撤销这份目录凭据，已写到本机的文件继续保留。

连接器在本机核对文件摘要并上报相对路径、大小和摘要。工作台保管设备与项目的绑定，绝对根路径保存在本机状态目录。Windows 凭据使用当前 Windows 账户的 DPAPI 加密。服务端配置决定允许同步的文件类型与大小。连接器跳过符号链接、目录联接和多重硬链接文件。单个目录绑定最多支持 10,000 份可同步原件。

写回时，连接器先校验下载内容的 SHA-256，再比对本机目标文件与任务记录的原始版本。如果用户已在本机改动文件，原文件保留，服务器版本写入带「海工冲突」的同目录文件。断网期间的交付保存在服务器，设备恢复后会继续执行并回传实际写入路径。

## 命令行

在下载目录运行以下命令。省略 `--folder` 可以使用系统文件夹选择器。

```powershell
python haigong-directory-connector.pyz pair --server http://127.0.0.1:18000 --code <网页配对码> --folder 'D:\海工项目'
python haigong-directory-connector.pyz run
python haigong-directory-connector.pyz status
python haigong-directory-connector.pyz stop
```

源码环境可将包名替换为 `desktop/workspace_connector.py`。默认状态目录位于 `%LOCALAPPDATA%\Haigong\workspace-connector`。集成测试可在子命令之前传入 `--state-dir <临时目录>`，使用 `run --once` 完成一次轮询与清单更新。

维护连接器后，可从仓库根目录运行 `python desktop/build_connector.py` 生成前端下载包，再执行 `python -m unittest discover -s desktop/tests -v`。测试会检查下载包与源文件一致，启动真实 Python 后台子进程，并在临时目录检验回写、冲突保留和重放。
