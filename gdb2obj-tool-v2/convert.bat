@echo off
chcp 65001 >nul
title GDB → OBJ Converter

echo ============================================
echo   ESRI GDB → Wavefront OBJ 转换工具
echo ============================================
echo.

if "%~1"=="" (
    echo 用法: 将 .gdb 文件夹 或 .gdb.zip 文件拖拽到本批处理文件上
    echo.
    echo 示例: convert.bat test.gdb
    echo        convert.bat test.gdb.zip
    echo.
    pause
    exit /b
)

set INPUT=%~1
set OUTPUT=%~dpn1.obj

echo 输入: %INPUT%
echo 输出: %OUTPUT%
echo.

python "%~dp0gdb2obj.py" "%INPUT%" "%OUTPUT%"

echo.
if %ERRORLEVEL%==0 (
    echo 转换成功！
) else (
    echo 转换失败，请检查上面的错误信息。
)

pause
