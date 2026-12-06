@echo off
title 计算机文化基础期末考试工具
cd /d "%~dp0"

echo ============================================================
echo   计算机文化基础期末考试工具（正式考试）
echo   学生入口: http://127.0.0.1:5050
echo   教师后台: http://127.0.0.1:5050/admin
echo   局域网设备请使用本机 IPv4 地址访问（启动后显示）
echo   请保持本窗口开启, 关闭窗口即停止服务
echo ============================================================
echo.

where python >nul 2>nul
if errorlevel 1 goto NOPYTHON

python app.py
echo.
echo 服务已停止.
goto END

:NOPYTHON
echo [错误] 未找到 Python. 请先安装 Python 3 (安装时勾选 Add Python to PATH),
echo        然后在本文件夹打开命令行执行: pip install flask

:END
pause
