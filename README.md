# KOSPI 200 · KOSDAQ 150 대시보드

KRX 데이터(pykrx)로 지수 구성 종목 350개의 주가, 시가총액, 수익률, 투자자별 순매수, 외국인 지분율을 보여줍니다.
접속할 때 최신 데이터를 가져오고, 10분 동안 캐시합니다.

## 로컬 실행
```
pip install -r requirements.txt
streamlit run app.py
```

## 배포 (Streamlit Community Cloud, 무료)
1. 이 폴더를 GitHub 저장소로 올린다.
2. https://share.streamlit.io 에서 GitHub로 로그인한 뒤 Create app을 누르고, 저장소와 `app.py`를 선택한다.
3. 배포된 `https://<이름>.streamlit.app` 주소로 접속한다.

KRX 계정이 필요해지면 앱 설정의 Secrets에 `KRX_ID`, `KRX_PW`를 넣는다.
