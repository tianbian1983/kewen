@echo off
chcp 65001 >nul
cd /d "%~dp0.."
echo ============================================
echo   配置 Gitee 自动推送（只需运行一次）
echo ============================================
echo.
echo 前提：
echo   1. 已在 gitee.com 新建空仓库（建议公开，便于播放器订阅 raw 直链）
echo   2. 已生成私人令牌：头像 -^> 设置 -^> 私人令牌，权限勾选 projects
echo.
set /p REPO_URL=请输入仓库地址（如 https://gitee.com/你的用户名/iptv-cn.git）：
set /p GIT_USER=请输入 Gitee 用户名：
set /p GIT_TOKEN=请输入私人令牌（32位十六进制，输入时可见，注意周围无人）：
echo.
python push_gitee.py --configure "%REPO_URL%" "%GIT_USER%" "%GIT_TOKEN%"
if errorlevel 1 goto end
echo.
echo 正在执行首次推送测试...
python push_gitee.py
:end
echo.
pause
