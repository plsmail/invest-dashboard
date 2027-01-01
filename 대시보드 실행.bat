@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 대시보드를 시작합니다. 이 창을 닫으면 대시보드도 꺼집니다.
python -m streamlit run app.py --server.port 8501
