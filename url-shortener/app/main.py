import logging
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from prometheus_client import make_asgi_app

from app.api.routes import health, item
from app.core.database import Base, write_engine
from app.core.metrics import (
    http_request_duration_seconds,
    http_request_total,
    initialize_metric_labels,
)

# 로그 등급은 INFO로 둔다(요청 값은 로그에 남기지 않는다).
logging.basicConfig(level=logging.INFO)


@asynccontextmanager  # 비동기 context manager를 만들기 위한 데코레이터
async def lifespan(app: FastAPI):
    """
    앱 시작/종료 시 실행되는 이벤트 핸들러.
    DB 테이블 생성을 여기서 수행해 DB 준비 후 실행을 보장.
    """
    # 시작 시: DB 테이블 생성 (이미 있으면 건너뜀)
    Base.metadata.create_all(bind=write_engine)  # Primary에 테이블 생성
    initialize_metric_labels()
    yield
    # 종료 시: 필요한 정리 작업 추가 가능


app = FastAPI(
    title="Infra Practice",
    description="인프라 실습용 API. /healthz(헬스체크), /items(DB 읽기·쓰기·삭제 확인)",
    version="1.0.0",
    lifespan=lifespan,  # 앱 시작/종료 시 실행되는 이벤트 핸들러
)

# --- /metrics 엔드포인트 마운트 -----------------------------------
# prometheus_client의 ASGI 앱을 /metrics 경로에 마운트
metrics_app = make_asgi_app() # 메트릭을 HTTP로 노출해주는 함수
app.mount("/metrics", metrics_app)


# --- HTTP 요청 미들웨어 -------------------------------------------
# 모든 요청에 대해 http_request_total 카운터 증가
@app.middleware("http")
async def record_http_metrics(request: Request, call_next):
    start = time.perf_counter()
    status_code = "500"

    try:
        response = await call_next(request)
        status_code = str(response.status_code)
        return response
    finally:
        # /metrics와 /metrics/ scrape 자체는 애플리케이션 지표에서 제외한다.
        if not request.url.path.startswith("/metrics"):
            # 라우팅이 끝난 뒤 scope에 들어온 템플릿 경로를 사용한다.
            # 일치하지 않은 요청은 실제 path 대신 "unmatched"로 묶는다.
            route = request.scope.get("route")
            route_path = getattr(route, "path", "unmatched")
            http_request_total.labels(
                method=request.method,
                path=route_path,
                status_code=status_code,
            ).inc()
            http_request_duration_seconds.labels(
                method=request.method,
                route=route_path,
                status_code=status_code,
            ).observe(time.perf_counter() - start)


app.include_router(health.router)  # 헬스체크 엔드포인트
app.include_router(item.router)  # DB 읽기·쓰기·삭제 확인 엔드포인트
