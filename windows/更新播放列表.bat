@echo off
chcp 65001 >nul
cd /d "%~dp0.."
echo ============================================
echo  正在更新中国大陆 IPTV 播放列表...
echo ============================================
python build.py %*
if errorlevel 1 (
  echo.
  echo 更新失败，未执行推送。
  pause
  exit /b 1
)
echo.
echo 更新完成，文件在 output 目录：china.m3u / china.txt / report.json
echo.
echo 正在推送到 Gitee（未配置时自动跳过）...
python push_gitee.py
pause
