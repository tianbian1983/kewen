@echo off
chcp 65001 >nul
set "TASK=IPTV-CN-DailyUpdate"
set "SCRIPT=%~dp0更新播放列表.bat"
schtasks /Query /TN "%TASK%" >nul 2>&1
if %errorlevel%==0 (
  echo 计划任务 "%TASK%" 已存在，先删除旧任务...
  schtasks /Delete /TN "%TASK%" /F >nul
)
schtasks /Create /TN "%TASK%" /TR "\"%SCRIPT%\"" /SC WEEKLY /D MON /ST 02:00 /F
echo.
echo 已注册每周一凌晨 02:00 自动更新并推送到 Gitee。
echo 条件：电脑开机且处于已登录状态（锁屏/息屏均可）。
echo 如需取消：schtasks /Delete /TN "%TASK%" /F
pause
