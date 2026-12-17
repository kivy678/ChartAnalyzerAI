"""실행 파일(PyInstaller) 진입점. .env와 chart.db는 실행하는 폴더에 둔다."""
import uvicorn

from app.main import app

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8000)
