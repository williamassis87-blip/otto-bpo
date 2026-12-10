"""Aplicação FastAPI: Otto — importador inteligente de notas para BPO (+ BPO Guard)."""
from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from app.auth import AcessoNegado, CsrfInvalido, LoginNecessario
from app.config import settings
from app.routers import api, notinhas, relatorios, web


def _eh_api(request: Request) -> bool:
    return request.url.path.startswith("/api/")


def create_app(secret_key: str | None = None, cookie_secure: bool | None = None) -> FastAPI:
    chave = secret_key or settings.secret_key
    if not chave or len(chave) < 32:
        raise RuntimeError("Defina SECRET_KEY com pelo menos 32 caracteres (veja .env.example).")

    app = FastAPI(title=settings.app_name, version="0.3.0", docs_url="/api/docs", redoc_url=None,
                  openapi_url="/api/openapi.json")
    app.add_middleware(
        SessionMiddleware,
        secret_key=chave,
        session_cookie="bpo_sessao",
        max_age=settings.session_max_age,
        same_site="lax",
        https_only=settings.cookie_secure if cookie_secure is None else cookie_secure,
    )

    @app.middleware("http")
    async def cabecalhos_seguranca(request: Request, call_next):
        resp = await call_next(request)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        if not request.url.path.startswith("/api/docs"):
            resp.headers.setdefault(
                "Content-Security-Policy",
                "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; frame-ancestors 'none'",
            )
        return resp

    @app.exception_handler(LoginNecessario)
    async def _login(request: Request, exc: LoginNecessario):
        if _eh_api(request):
            return JSONResponse({"detail": "Autenticação necessária."}, status_code=401)
        return RedirectResponse("/login", status_code=303)

    @app.exception_handler(AcessoNegado)
    async def _negado(request: Request, exc: AcessoNegado):
        if _eh_api(request):
            return JSONResponse({"detail": "Seu perfil não tem permissão para esta ação."}, status_code=403)
        from app.web_utils import templates

        return templates.TemplateResponse(
            request, "erro.html", {"usuario": None, "menu": [], "mensagem": "Seu perfil não tem permissão para esta tela."},
            status_code=403,
        )

    @app.exception_handler(CsrfInvalido)
    async def _csrf(request: Request, exc: CsrfInvalido):
        if _eh_api(request):
            return JSONResponse({"detail": "Token CSRF ausente ou inválido."}, status_code=403)
        return RedirectResponse(request.url.path if request.url.path == "/login" else "/", status_code=303)

    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
    app.include_router(api.router)
    app.include_router(web.router)
    app.include_router(notinhas.router)
    app.include_router(relatorios.router)
    return app

# Execução: uvicorn app.main:create_app --factory
