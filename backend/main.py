"""
启动uvicorn
"""
import uvicorn

if __name__ == '__main__':
    uvicorn.run(app="backend.api.app:app", host="127.0.0.1", port=8000)
