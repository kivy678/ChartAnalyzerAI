# PyInstaller로 윈도우 실행 파일을 만든다.
# 저장소 폴더에서 실행: powershell -ExecutionPolicy Bypass -File .\build.ps1
# 결과: dist\ChartAnalyzerAI\ChartAnalyzerAI.exe (폴더째 옮겨서 사용)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

function Invoke-Checked {
    param([string]$Exe, [string[]]$Arguments)
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw "실패 (코드 $LASTEXITCODE): $Exe $($Arguments -join ' ')" }
}

# 1. 가상환경 (.venv). pandas 3 때문에 Python 3.11 이상이 필요하다
$py = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) {
    if (Get-Command py -ErrorAction SilentlyContinue) {
        Invoke-Checked "py" @("-3", "-m", "venv", ".venv")
    } else {
        Invoke-Checked "python" @("-m", "venv", ".venv")
    }
}
$ver = & $py -c "import sys; print('%d.%d' % sys.version_info[:2])"
if ([version]$ver -lt [version]"3.11") {
    throw "Python 3.11 이상이 필요합니다 (지금 $ver). .venv 폴더를 지우고 새 Python으로 다시 실행하세요"
}

# 2. 의존성과 PyInstaller
Invoke-Checked $py @("-m", "pip", "install", "--upgrade", "pip")
Invoke-Checked $py @("-m", "pip", "install", "-r", "requirements.txt", "pyinstaller==6.22.3")

# 3. 빌드. --onedir: --onefile보다 실행이 빠르고 백신 오탐이 적다. 웹 화면(app/static)도 같이 넣는다
Invoke-Checked $py @("-m", "PyInstaller", "--noconfirm", "--clean", "--onedir", "--name", "ChartAnalyzerAI",
    "--add-data", "app/static;app/static", "run.py")

# 4. 설정 예시를 실행 파일 옆에 둔다
$out = Join-Path $PSScriptRoot "dist\ChartAnalyzerAI"
Copy-Item ".env.example" (Join-Path $out ".env.example") -Force
Write-Host ""
Write-Host "완료: $out\ChartAnalyzerAI.exe"
Write-Host "같은 폴더의 .env.example을 .env로 복사해 API_TOKEN을 채운 뒤 실행하세요. DB(chart.db)도 그 폴더에 생깁니다."
