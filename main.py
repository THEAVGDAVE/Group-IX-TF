"""Entry point: the core app (upload + n8n tool endpoints) plus the front-end routes.

Run:  uvicorn main:app --reload --host 0.0.0.0 --port 8000
"""
from hannah_insights import router as insights_router
from hannah_routes import router
from tools_api import app

app.include_router(router)
app.include_router(insights_router)
