import os

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from telemetry import setup_telemetry
from chat_route import router, UPLOAD_DIR
from auth_route import router as auth_router
from db import init_db

from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

from telemetry import tracer

app = FastAPI()

# Configure CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",  # Vite default
        "http://127.0.0.1:5173",  # Vite default
        "http://localhost:51328",  # Your specific origin
        "http://127.0.0.1:51328",  # Your specific origin
        "http://localhost:51332",  # Your specific origin
        "http://127.0.0.1:51332",  # Your specific origin
        "http://localhost:51320",  # Your specific origin
        "http://127.0.0.1:51320",  # Your specific origin
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

setup_telemetry()
FastAPIInstrumentor.instrument_app(app)

init_db()

os.makedirs(UPLOAD_DIR, exist_ok=True)
app.mount("/uploads", StaticFiles(directory=UPLOAD_DIR), name="uploads")

app.include_router(auth_router)
app.include_router(router)