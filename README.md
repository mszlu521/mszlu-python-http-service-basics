# Python HTTP Service Basics

这是《Python HTTP 服务入门：从请求契约到可恢复任务 API》的最终源码，供完成正文教程后对照。学习步骤、代码变更位置、运行命令和练习答案都在课程正文中；请从课程第 00 篇开始跟做，不要直接从此仓库学习。

## 运行环境

- Python 3.11 或更高版本
- Windows 10/11：PowerShell 7.4+
- Linux：Bash
- 只使用 Python 标准库，不需要安装第三方依赖

## 运行测试

Windows PowerShell：

```powershell
py -3 -m unittest -v
```

Linux：

```sh
python3 -m unittest -v
```

测试使用临时目录与合成任务，不访问个人数据或外部服务。

## 启动本地服务

Windows PowerShell：

```powershell
py -3 server.py --data .\study-tasks.json --port 8088
```

Linux：

```sh
python3 server.py --data ./study-tasks.json --port 8088
```

服务只监听 `127.0.0.1`，不用于公网部署。默认数据路径由启动参数指定；不要将已有业务文件作为 `--data` 参数。

课程正文： https://www.mszlu.com
