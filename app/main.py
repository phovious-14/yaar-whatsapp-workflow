from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.api.router import api_router
from app.core.config import settings
from app.core.database import engine
from app.core.logging import configure_logging


def run_migrations() -> None:
    if settings.run_migrations_on_startup:
        import alembic.config
        import alembic.command
        import structlog

        logger = structlog.get_logger(__name__)
        logger.warning("startup_migrations_enabled")
        alembic_cfg = alembic.config.Config("alembic.ini")
        alembic.command.upgrade(alembic_cfg, "head")
        logger.info("migrations_completed_successfully")


def create_app() -> FastAPI:
    # Configure JSON logs before routes start handling webhook traffic.
    configure_logging()

    # Run database migrations on startup in managed environments.
    run_migrations()

    # Keep the app factory small so tests and workers can import it safely.
    managed = settings.app_env in {"staging", "production"}
    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        docs_url=None if managed else "/docs",
        redoc_url=None if managed else "/redoc",
        openapi_url=None if managed else "/openapi.json",
    )
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=["*.run.app", "localhost", "127.0.0.1", "testserver"],
    )

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        response.headers["Cache-Control"] = "no-store"
        return response
    app.include_router(api_router, prefix=settings.api_v1_prefix)



    # Mount admin panel pages and api routes at root level
    from app.api.routes.admin import router as admin_router
    app.include_router(admin_router)
    from app.api.routes.email_campaigns import router as email_campaigns_router
    app.include_router(email_campaigns_router)

    from fastapi.responses import HTMLResponse

    @app.get("/", response_class=HTMLResponse, tags=["system"])
    async def root_page():
        html_content = r"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Yaar B2B2C Sourcing Agent - Backend Console</title>
    <meta name="description" content="The FastAPI backend engine powering Yaar's WhatsApp-first B2B2C sourcing coordinator. Integrated with Meta Webhooks, Vertex AI, and Cloud Run.">
    <link href="https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700&family=Fira+Code:wght@400;500&display=swap" rel="stylesheet">
    <style>
        :root {
            --bg-color: #f8fafc;
            --card-bg: #ffffff;
            --card-border: #e2e8f0;
            --text-primary: #0f172a;
            --text-secondary: #475569;
            --text-muted: #94a3b8;
            --accent-orange: #f97316;
            --accent-orange-hover: #ea580c;
            --accent-orange-light: #ffedd5;
            --terminal-bg: #0f172a;
        }

        * {
            box-sizing: border-box;
            margin: 0;
            padding: 0;
        }

        body {
            font-family: 'Inter', -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
            background-color: var(--bg-color);
            color: var(--text-primary);
            min-height: 100vh;
            display: flex;
            flex-direction: column;
            justify-content: space-between;
            overflow-x: hidden;
        }

        header {
            padding: 2rem;
            max-width: 1200px;
            width: 100%;
            margin: 0 auto;
            display: flex;
            justify-content: space-between;
            align-items: center;
        }

        .logo-group {
            display: flex;
            align-items: center;
            gap: 0.5rem;
        }

        .logo-icon {
            width: 32px;
            height: 32px;
            color: var(--accent-orange);
        }

        .logo {
            font-family: 'Inter', sans-serif;
            font-size: 1.5rem;
            font-weight: 800;
            color: var(--text-primary);
            letter-spacing: -0.5px;
        }

        main {
            flex-grow: 1;
            max-width: 1200px;
            width: 100%;
            margin: 0 auto;
            padding: 0 2rem 4rem 2rem;
            display: flex;
            flex-direction: column;
            gap: 2rem;
        }

        .hero {
            text-align: left;
            margin-bottom: 1rem;
            padding: 3rem 0;
            border-bottom: 1px solid var(--card-border);
        }

        .hero h1 {
            font-size: 2.25rem;
            font-weight: 700;
            margin-bottom: 1rem;
            letter-spacing: -0.75px;
            line-height: 1.1;
            color: var(--text-primary);
        }

        .hero p {
            font-size: 1.05rem;
            color: var(--text-secondary);
            max-width: 800px;
            font-weight: 400;
            line-height: 1.6;
        }

        .hero-actions {
            display: flex;
            justify-content: flex-start;
            align-items: center;
            gap: 1rem;
            margin-top: 2rem;
            flex-wrap: wrap;
        }

        .btn-whatsapp {
            display: inline-flex;
            align-items: center;
            gap: 0.5rem;
            background: var(--accent-orange);
            color: #ffffff !important;
            text-decoration: none;
            padding: 0.75rem 1.5rem;
            border-radius: 6px;
            font-weight: 600;
            font-size: 0.9rem;
            transition: background-color 0.2s ease, transform 0.1s ease;
            cursor: pointer;
            border: none;
        }

        .btn-whatsapp:hover {
            background: var(--accent-orange-hover);
        }

        .btn-whatsapp:active {
            transform: translateY(1px);
        }

        .btn-whatsapp svg {
            width: 16px;
            height: 16px;
            fill: currentColor;
        }

        .btn-secondary {
            display: inline-flex;
            align-items: center;
            gap: 0.5rem;
            background: #ffffff;
            color: var(--text-secondary) !important;
            text-decoration: none;
            padding: 0.75rem 1.5rem;
            border-radius: 6px;
            font-weight: 500;
            font-size: 0.9rem;
            border: 1px solid var(--card-border);
            transition: all 0.2s ease;
            cursor: pointer;
        }

        .btn-secondary:hover {
            background: #f1f5f9;
            color: var(--text-primary) !important;
        }

        .btn-secondary:active {
            transform: translateY(1px);
        }

        .btn-secondary svg {
            width: 16px;
            height: 16px;
        }

        .hero-features {
            display: flex;
            justify-content: flex-start;
            gap: 1rem;
            margin-top: 2rem;
            flex-wrap: wrap;
        }

        .hero-feature-item {
            display: flex;
            align-items: center;
            gap: 0.5rem;
            font-size: 0.8rem;
            color: var(--text-secondary);
            background: #ffffff;
            padding: 0.4rem 0.8rem;
            border-radius: 4px;
            border: 1px solid var(--card-border);
        }

        .dashboard-grid {
            display: grid;
            grid-template-columns: 1.4fr 1fr;
            gap: 3rem;
            align-items: start;
        }

        @media (max-width: 1024px) {
            .dashboard-grid {
                grid-template-columns: 1fr;
                gap: 2rem;
            }
        }

        .card {
            background: var(--card-bg);
            border: 1px solid var(--card-border);
            border-radius: 8px;
            padding: 2rem;
            box-shadow: 0 1px 3px rgba(0,0,0,0.02);
            display: flex;
            flex-direction: column;
            justify-content: space-between;
        }

        .card-header-area {
            margin-bottom: 2rem;
        }

        .card-title {
            font-size: 1.25rem;
            font-weight: 600;
            color: var(--text-primary);
        }

        .card-subtitle {
            font-size: 0.85rem;
            color: var(--text-secondary);
            margin-top: 0.25rem;
        }

        /* Flowchart Graphic */
        .flowchart {
            background: #f1f5f9;
            border-radius: 6px;
            padding: 1.5rem 1rem;
            margin-bottom: 2rem;
            display: flex;
            justify-content: space-between;
            align-items: center;
            position: relative;
            overflow-x: auto;
        }

        .flow-node {
            display: flex;
            flex-direction: column;
            align-items: center;
            gap: 0.4rem;
            z-index: 2;
            transition: all 0.2s ease;
            min-width: 70px;
        }

        .flow-icon {
            width: 36px;
            height: 36px;
            border-radius: 50%;
            background: #ffffff;
            border: 1px solid var(--card-border);
            display: flex;
            align-items: center;
            justify-content: center;
            font-size: 1rem;
            color: var(--text-muted);
            transition: all 0.2s ease;
        }

        .flow-label {
            font-size: 0.65rem;
            color: var(--text-secondary);
            font-weight: 500;
            text-align: center;
            text-transform: uppercase;
            letter-spacing: 0.5px;
        }

        .flow-node.active .flow-icon {
            background: var(--accent-orange-light);
            border-color: var(--accent-orange);
            color: var(--accent-orange);
            transform: scale(1.05);
        }

        .flow-node.active .flow-label {
            color: var(--text-primary);
            font-weight: 600;
        }

        .flow-arrow {
            height: 2px;
            background: var(--card-border);
            flex: 1;
            margin: 0 -4px;
            margin-top: -12px;
            position: relative;
            min-width: 12px;
        }

        .flow-arrow.active {
            background: var(--accent-orange);
        }

        /* Integration Panel */
        .integrations-panel {
            display: grid;
            grid-template-columns: 1fr 1fr;
            gap: 1rem;
            margin-bottom: 2rem;
        }

        @media (max-width: 640px) {
            .integrations-panel {
                grid-template-columns: 1fr;
            }
        }

        .integration-item {
            background: #ffffff;
            border: 1px solid var(--card-border);
            border-radius: 6px;
            padding: 0.75rem 1rem;
            display: flex;
            justify-content: space-between;
            align-items: center;
        }

        .integration-info {
            display: flex;
            flex-direction: column;
            gap: 0.15rem;
        }

        .integration-name {
            font-size: 0.85rem;
            font-weight: 600;
            color: var(--text-primary);
        }

        .integration-desc {
            font-size: 0.75rem;
            color: var(--text-secondary);
        }

        .integration-status {
            font-size: 0.7rem;
            padding: 0.15rem 0.4rem;
            border-radius: 4px;
            font-weight: 600;
            letter-spacing: 0.25px;
            text-transform: uppercase;
            border: 1px solid var(--card-border);
            background: #f8fafc;
            color: var(--text-secondary);
        }

        .status-verified, .status-connected, .status-active {
            background: var(--accent-orange-light);
            border: 1px solid rgba(249, 115, 22, 0.2);
            color: var(--accent-orange);
        }

        /* Webhook Event Stream Terminal */
        .terminal-container {
            background: var(--terminal-bg);
            border-radius: 6px;
            overflow: hidden;
            box-shadow: 0 4px 6px -1px rgba(0, 0, 0, 0.05);
        }

        .terminal-header {
            background: #090d16;
            padding: 0.6rem 1rem;
            display: flex;
            align-items: center;
            border-bottom: 1px solid rgba(255,255,255,0.05);
        }

        .terminal-dot {
            width: 8px;
            height: 8px;
            border-radius: 50%;
            margin-right: 4px;
        }

        .dot-close { background: #ef4444; }
        .dot-minimize { background: #eab308; }
        .dot-expand { background: #22c55e; }

        .terminal-title {
            font-family: 'Fira Code', monospace;
            font-size: 0.7rem;
            color: #64748b;
            margin-left: 0.5rem;
        }

        .terminal-badge {
            margin-left: auto;
            background: rgba(249, 115, 22, 0.15);
            border: 1px solid rgba(249, 115, 22, 0.3);
            color: var(--accent-orange);
            padding: 0.15rem 0.4rem;
            border-radius: 3px;
            font-size: 0.6rem;
            font-weight: 600;
            letter-spacing: 0.5px;
            text-transform: uppercase;
        }

        .terminal-body {
            padding: 1rem;
            height: 300px;
            overflow-y: auto;
            font-family: 'Fira Code', 'Courier New', monospace;
            font-size: 0.75rem;
            line-height: 1.5;
            color: #cbd5e1;
        }

        /* JSON syntax highlighting */
        .terminal-code .key { color: #38bdf8; }
        .terminal-code .string { color: #34d399; }
        .terminal-code .number { color: #fb923c; }
        .terminal-code .boolean { color: #a78bfa; }
        .terminal-code .null { color: #f87171; }
        .terminal-code .comment { color: #475569; font-style: italic; }

        /* Phone Mockup */
        .phone-mockup {
            background: #ffffff;
            border: 8px solid #0f172a;
            border-radius: 28px;
            height: 580px;
            width: 100%;
            max-width: 320px;
            margin: 0 auto;
            display: flex;
            flex-direction: column;
            position: relative;
            box-shadow: 0 10px 25px -5px rgba(0, 0, 0, 0.05);
            overflow: hidden;
        }

        .phone-notch {
            width: 110px;
            height: 16px;
            background: #0f172a;
            position: absolute;
            top: 0;
            left: 50%;
            transform: translateX(-50%);
            border-bottom-left-radius: 8px;
            border-bottom-right-radius: 8px;
            z-index: 10;
        }

        .phone-screen {
            flex: 1;
            display: flex;
            flex-direction: column;
            background: #f8fafc;
            padding-top: 16px;
            position: relative;
        }

        .wa-header {
            background: #ffffff;
            padding: 0.75rem 1rem;
            display: flex;
            align-items: center;
            gap: 0.6rem;
            border-bottom: 1px solid var(--card-border);
            z-index: 2;
        }

        .wa-avatar {
            width: 30px;
            height: 30px;
            border-radius: 50%;
            background: var(--accent-orange-light);
            display: flex;
            align-items: center;
            justify-content: center;
            color: var(--accent-orange);
            font-weight: 700;
            font-size: 0.8rem;
        }

        .wa-info {
            display: flex;
            flex-direction: column;
        }

        .wa-name {
            font-size: 0.8rem;
            font-weight: 600;
            color: var(--text-primary);
        }

        .wa-status {
            font-size: 0.65rem;
            color: var(--text-secondary);
        }

        .wa-chat-area {
            flex: 1;
            padding: 0.75rem;
            display: flex;
            flex-direction: column;
            gap: 0.5rem;
            overflow-y: auto;
            scroll-behavior: smooth;
        }

        .chat-bubble {
            max-width: 85%;
            padding: 0.5rem 0.75rem;
            border-radius: 6px;
            font-size: 0.75rem;
            line-height: 1.4;
            position: relative;
            animation: bubble-bounce 0.2s ease-out forwards;
            opacity: 0;
            transform: translateY(4px);
        }

        @keyframes bubble-bounce {
            to {
                opacity: 1;
                transform: translateY(0);
            }
        }

        .bubble-buyer {
            background: #ffffff;
            color: var(--text-primary);
            border: 1px solid var(--card-border);
            align-self: flex-end;
            border-top-right-radius: 0;
        }

        .bubble-agent {
            background: var(--accent-orange-light);
            color: #9a3412;
            border: 1px solid rgba(249, 115, 22, 0.15);
            align-self: flex-start;
            border-top-left-radius: 0;
        }

        .bubble-supplier {
            background: #f1f5f9;
            color: var(--text-primary);
            border: 1px solid var(--card-border);
            align-self: flex-start;
            border-top-left-radius: 0;
        }

        .bubble-time {
            display: block;
            text-align: right;
            font-size: 0.55rem;
            color: var(--text-muted);
            margin-top: 0.15rem;
        }

        .wa-footer {
            background: #ffffff;
            padding: 0.5rem;
            display: flex;
            align-items: center;
            gap: 0.5rem;
            border-top: 1px solid var(--card-border);
        }

        .wa-input-mock {
            background: #f1f5f9;
            border-radius: 4px;
            padding: 0.4rem 0.6rem;
            color: var(--text-secondary);
            font-size: 0.75rem;
            flex: 1;
        }

        .wa-send-mock {
            width: 26px;
            height: 26px;
            border-radius: 50%;
            background: var(--accent-orange);
            color: white;
            display: flex;
            align-items: center;
            justify-content: center;
            font-size: 0.75rem;
        }

        .typing-indicator {
            display: flex;
            align-items: center;
            gap: 4px;
            padding: 0.4rem 0.6rem !important;
            background: var(--accent-orange-light) !important;
            border: 1px solid rgba(249, 115, 22, 0.15);
            align-self: flex-start;
            border-radius: 6px;
            border-top-left-radius: 0;
        }

        .typing-indicator span {
            width: 4px;
            height: 4px;
            background-color: var(--accent-orange);
            border-radius: 50%;
            display: inline-block;
            animation: typing-bounce 1.4s infinite ease-in-out both;
        }

        .typing-indicator span:nth-child(1) { animation-delay: -0.32s; }
        .typing-indicator span:nth-child(2) { animation-delay: -0.16s; }

        @keyframes typing-bounce {
            0%, 80%, 100% { transform: scale(0); }
            40% { transform: scale(1.0); }
        }

        /* Scenario Pickers */
        .scenarios-container {
            margin-top: 1.5rem;
            background: #f1f5f9;
            border-radius: 6px;
            padding: 1rem;
        }

        .scenarios-title {
            font-size: 0.75rem;
            font-weight: 600;
            text-transform: uppercase;
            letter-spacing: 0.5px;
            color: var(--text-secondary);
            margin-bottom: 0.6rem;
        }

        .scenarios-btn-group {
            display: grid;
            grid-template-columns: repeat(3, 1fr);
            gap: 0.5rem;
        }

        .scenario-btn {
            background: #ffffff;
            border: 1px solid var(--card-border);
            border-radius: 4px;
            padding: 0.4rem;
            color: var(--text-secondary);
            font-size: 0.7rem;
            font-weight: 600;
            cursor: pointer;
            text-align: center;
            transition: all 0.2s ease;
        }

        .scenario-btn:hover {
            border-color: var(--text-muted);
            color: var(--text-primary);
        }

        .scenario-btn.active {
            background: var(--accent-orange);
            border-color: var(--accent-orange);
            color: #ffffff;
        }

        footer {
            padding: 2rem;
            text-align: left;
            font-size: 0.8rem;
            color: var(--text-secondary);
            border-top: 1px solid var(--card-border);
            max-width: 1200px;
            width: 100%;
            margin: 0 auto;
        }

        footer a {
            color: var(--accent-orange);
            text-decoration: none;
        }

        footer a:hover {
            text-decoration: underline;
        }
    </style>
</head>
<body>
    <header>
        <div class="logo-group">
            <svg class="logo-icon" viewBox="0 0 100 100" fill="none" stroke="currentColor" stroke-width="4.5" stroke-linecap="round" stroke-linejoin="round">
                <path d="M 37 48 L 47 18 L 66 18 L 55 40 L 70 40 L 56 53 L 60 53 L 57 56 L 43 60 L 46 48 Z" />
                <path d="M 42 63 L 57 60 L 53 64 L 42 64 Z" />
                <path d="M 41 70 L 53 67 L 49 71 L 41 71 Z" />
                <path d="M 40 77 L 49 74 L 44 81 Z" />
            </svg>
            <div class="logo">YAAR</div>
        </div>
    </header>

    <main>
        <div class="hero">
            <h1>Yaar Sourcing Agent</h1>
            <p>This backend gateway service operates the Meta Webhook pipeline, database schemas, and AI agent execution for Yaar B2B2C sourcing pilot. It processes informal messages over WhatsApp, builds structured RFQs, matches verified suppliers, and gathers quotes in minutes.</p>
            
            <div class="hero-actions">
                <a href="https://wa.me/919213505906" target="_blank" class="btn-whatsapp">
                    <svg viewBox="0 0 24 24">
                        <path d="M12.031 2c-5.514 0-9.999 4.486-9.999 10 0 1.944.563 3.757 1.533 5.297l-1.565 5.703 5.836-1.529c1.464.846 3.167 1.329 4.981 1.329 5.514 0 10.001-4.486 10.001-10s-4.487-10-10.001-10zm0 18.067c-1.579 0-3.12-.424-4.464-1.226l-.32-.19-3.32.87.886-3.228-.209-.333c-.878-1.401-1.34-3.024-1.34-4.704 0-4.821 3.921-8.742 8.747-8.742 4.828 0 8.746 3.922 8.746 8.742 0 4.821-3.918 8.742-8.746 8.742zm4.781-6.046c-.262-.132-1.556-.768-1.797-.855-.241-.088-.417-.132-.593.132-.176.264-.679.855-.832 1.031-.153.176-.307.198-.569.066-.262-.132-1.11-.409-2.113-1.302-.782-.697-1.309-1.558-1.462-1.822-.153-.264-.016-.407.115-.538.118-.118.262-.307.394-.461.132-.153.176-.264.263-.44.088-.176.044-.33-.022-.462-.066-.132-.593-1.428-.813-1.956-.214-.517-.449-.446-.619-.455l-.527-.01c-.183 0-.481.069-.733.341-.252.272-.962.94-.962 2.29 0 1.35.98 2.652 1.117 2.84.137.188 1.928 2.945 4.671 4.13.652.282 1.162.451 1.559.577.656.208 1.252.179 1.724.108.526-.079 1.619-.662 1.848-1.301.23-.639.23-1.187.161-1.301-.069-.115-.253-.198-.515-.33z"/>
                    </svg>
                    Try Yaar Sourcing Agent
                </a>
                
                <a href="https://yaar.buzz" target="_blank" class="btn-secondary">
                    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.25" stroke-linecap="round" stroke-linejoin="round">
                        <path d="M18 6L6 18M18 6H8M18 6V16"/>
                    </svg>
                    yaar.buzz
                </a>
            </div>
            
            <div class="hero-features">
                <div class="hero-feature-item">
                    WhatsApp Business Shell
                </div>
                <div class="hero-feature-item">
                    Vertex AI Semantic Extraction
                </div>
                <div class="hero-feature-item">
                    Pub/Sub Push Asynchronous Queue
                </div>
                <div class="hero-feature-item">
                    Cloud Tasks Supplier Followups
                </div>
            </div>
        </div>

        <div class="dashboard-grid">
            <!-- Left Card: Pipeline Controller -->
            <div class="card">
                <div class="card-header-area">
                    <div class="card-title">Pipeline Controller</div>
                    <div class="card-subtitle">B2B2C pipeline flow showing integrations during each simulation step.</div>
                </div>

                <!-- Integration Pipeline Graphic -->
                <div class="flowchart">
                    <div class="flow-node" id="node-buyer">
                        <div class="flow-icon">📱</div>
                        <div class="flow-label">Buyer</div>
                    </div>
                    <div class="flow-arrow" id="arrow-1"></div>
                    <div class="flow-node" id="node-wa">
                        <div class="flow-icon">💬</div>
                        <div class="flow-label">Meta API</div>
                    </div>
                    <div class="flow-arrow" id="arrow-2"></div>
                    <div class="flow-node" id="node-webhook">
                        <div class="flow-icon">🌐</div>
                        <div class="flow-label">Webhook</div>
                    </div>
                    <div class="flow-arrow" id="arrow-3"></div>
                    <div class="flow-node" id="node-run">
                        <div class="flow-icon">🚀</div>
                        <div class="flow-label">Cloud Run</div>
                    </div>
                    <div class="flow-arrow" id="arrow-4"></div>
                    <div class="flow-node" id="node-vertex">
                        <div class="flow-icon">🧠</div>
                        <div class="flow-label">Vertex AI</div>
                    </div>
                    <div class="flow-arrow" id="arrow-5"></div>
                    <div class="flow-node" id="node-db">
                        <div class="flow-icon">🗄️</div>
                        <div class="flow-label">Cloud SQL</div>
                    </div>
                    <div class="flow-arrow" id="arrow-6"></div>
                    <div class="flow-node" id="node-tasks">
                        <div class="flow-icon">⏳</div>
                        <div class="flow-label">Cloud Tasks</div>
                    </div>
                    <div class="flow-arrow" id="arrow-7"></div>
                    <div class="flow-node" id="node-supplier">
                        <div class="flow-icon">🏭</div>
                        <div class="flow-label">Supplier</div>
                    </div>
                </div>

                <!-- Webhook JSON Log Output -->
                <div class="terminal-container">
                    <div class="terminal-header">
                        <div class="terminal-dot dot-close"></div>
                        <div class="terminal-dot dot-minimize"></div>
                        <div class="terminal-dot dot-expand"></div>
                        <span class="terminal-title">webhook_stream_listener.log</span>
                        <span class="terminal-badge">Payload Stream</span>
                    </div>
                    <div class="terminal-body" id="terminalBody">
                        <pre class="terminal-code" id="terminalCode"><span class="comment">// Select a sourcing scenario on the right to start webhook simulation...</span></pre>
                    </div>
                </div>
            </div>

            <!-- Right Card: Agent Simulator -->
            <div class="card">
                <div class="card-header-area">
                    <div class="card-title">Agent Simulator</div>
                    <div class="card-subtitle">Emulator of Yaar Agent's verified business sourcing loops.</div>
                </div>

                <!-- Phone Mockup -->
                <div class="phone-mockup">
                    <div class="phone-notch"></div>
                    <div class="phone-screen">
                        <div class="wa-header">
                            <div class="wa-avatar">Y</div>
                            <div class="wa-info">
                                <span class="wa-name">Yaar Sourcing Agent</span>
                                <span class="wa-status" id="waStatus">online</span>
                            </div>
                        </div>
                        <div class="wa-chat-area" id="waChatArea">
                            <!-- Injected by script -->
                        </div>
                        <div class="wa-footer">
                            <div class="wa-input-mock" id="waInputMock">Type a message...</div>
                            <div class="wa-send-mock">⚡</div>
                        </div>
                    </div>
                </div>

                <!-- Scenario Toggles -->
                <div class="scenarios-container">
                    <div class="scenarios-title">
                        <span>Choose Sourcing Scenario</span>
                        <span style="color: var(--accent-orange); font-size: 0.75rem;" id="simulatingLabel"></span>
                    </div>
                    <div class="scenarios-btn-group">
                        <button class="scenario-btn active" onclick="playScenario('fasteners')" id="btn-fasteners">Hex Bolts</button>
                        <button class="scenario-btn" onclick="playScenario('metals')" id="btn-metals">GI Pipes</button>
                        <button class="scenario-btn" onclick="playScenario('fabrication')" id="btn-fabrication">MS Brackets</button>
                    </div>
                </div>
            </div>
        </div>
    </main>

    <script>
        const scenarios = {
            fasteners: {
                name: "Hex Bolts Sourcing",
                messages: [
                    {
                        sender: "buyer",
                        text: "Hi Yaar, I need 5000 units of SS 304 M10 hex bolts delivered to Mumbai by next week.",
                        activeNodes: ["node-buyer", "node-wa", "node-webhook"],
                        payload: {
                            event: "inbound_whatsapp_message",
                            direction: "inbound",
                            from: "919876543210",
                            profile_name: "Krishn Panchal",
                            message_id: "wamid.HBgLOTE5ODc2NTQzMjEwFQIAERgSQjE4RDNBQzU3ODk2QzI0OTZCAA==",
                            timestamp: 1781107479,
                            type: "text",
                            body: "Hi Yaar, I need 5000 units of SS 304 M10 hex bolts delivered to Mumbai by next week."
                        }
                    },
                    {
                        sender: "agent",
                        text: "Got it! I have parsed your inquiry:<br>• <b>Product:</b> SS 304 Hex Bolts<br>• <b>Size:</b> M10<br>• <b>Qty:</b> 5000 units<br>• <b>Location:</b> Mumbai<br><br>I am matching and sending this to verified suppliers now.",
                        activeNodes: ["node-webhook", "node-run", "node-vertex", "node-db"],
                        payload: {
                            action: "parse_inquiry_intent",
                            agent: "InquiryExtractorAgent",
                            model: "gemini-2.5-flash",
                            database_write: "INSERT INTO inquiries (buyer_id, raw_message, status, structured_json) VALUES (...)",
                            structured_extraction: {
                                product_category: "fasteners",
                                product_name: "SS 304 Hex Bolts",
                                size: "M10",
                                quantity: 5000,
                                location: "Mumbai",
                                urgency: "urgent"
                            },
                            status: "inquiry_created",
                            inquiry_id: "inq_8a7df932",
                            next_pipeline_step: "route_matching_suppliers"
                        }
                    },
                    {
                        sender: "supplier",
                        text: "<b>[Supplier Response]</b><br>We can supply 5000 units of SS 304 M10 at Rs. 14/unit. Delivery in 5 days.",
                        activeNodes: ["node-supplier", "node-wa", "node-webhook"],
                        payload: {
                            event: "supplier_quote_webhook",
                            direction: "inbound",
                            from: "919988776655",
                            shop: "Mahalaxmi Fasteners",
                            inquiry_ref: "YQ-8A7DF9",
                            quote: {
                                price: 14.00,
                                currency: "INR",
                                delivery_days: 5,
                                stock_status: "ready"
                            }
                        }
                    },
                    {
                        sender: "agent",
                        text: "<b>[Quote Parsed]</b><br>Found a match! Cheapest/Fastest offer:<br>• Price: Rs. 14 / unit<br>• ETA: 5 days<br><br>Reply with <b>Confirm</b> to book this order.",
                        activeNodes: ["node-run", "node-vertex", "node-wa", "node-buyer"],
                        payload: {
                            action: "send_whatsapp_message",
                            recipient: "919876543210",
                            template_name: "buyer_quote_summary",
                            message_parameters: {
                                body: "Found a match! Cheapest/Fastest offer:\\n• Price: Rs. 14 / unit\\n• ETA: 5 days",
                                button: "Confirm"
                            }
                        }
                    },
                    {
                        sender: "buyer",
                        text: "Confirm",
                        activeNodes: ["node-buyer", "node-wa", "node-webhook"],
                        payload: {
                            event: "inbound_whatsapp_message",
                            direction: "inbound",
                            from: "919876543210",
                            message_id: "wamid.HBgLOTE5ODc2NTQzMjEwFQIAERgSMzEyQTU4QkQ2RDM4QzgxQkZB==",
                            type: "button_reply",
                            button_payload: "Confirm"
                        }
                    },
                    {
                        sender: "agent",
                        text: "Order confirmed! Supplier has been notified. Booking reference generated: <b>#INQ-94829</b>.",
                        activeNodes: ["node-webhook", "node-run", "node-db", "node-tasks", "node-wa", "node-buyer", "node-supplier"],
                        payload: {
                            action: "finalize_order",
                            inquiry_id: "inq_8a7df932",
                            status: "order_booked",
                            reference: "INQ-94829",
                            triggered_tasks: ["notify_supplier_order", "schedule_delivery_followup"]
                        }
                    }
                ]
            },
            metals: {
                name: "GI Pipes Sourcing",
                messages: [
                    {
                        sender: "buyer",
                        text: "Looking for 100 meters of Galvanized Iron (GI) pipes, 2-inch diameter, Grade B.",
                        activeNodes: ["node-buyer", "node-wa", "node-webhook"],
                        payload: {
                            event: "inbound_whatsapp_message",
                            direction: "inbound",
                            from: "919876543210",
                            profile_name: "Krishn Panchal",
                            message_id: "wamid.HBgLOTE5ODc2NTQzMjEwFQIAERgSMzQ1RDNBQzU3ODk2QzI0OTZCAA==",
                            timestamp: 1781108200,
                            type: "text",
                            body: "Looking for 100 meters of Galvanized Iron (GI) pipes, 2-inch diameter, Grade B."
                        }
                    },
                    {
                        sender: "agent",
                        text: "Inquiry parsed:<br>• <b>Product:</b> GI Pipes<br>• <b>Diameter:</b> 2-inch<br>• <b>Qty:</b> 100 meters<br>• <b>Grade:</b> Grade B<br><br>Routing this to verified steel and pipe distributors now...",
                        activeNodes: ["node-webhook", "node-run", "node-vertex", "node-db"],
                        payload: {
                            action: "parse_inquiry_intent",
                            agent: "InquiryExtractorAgent",
                            model: "gemini-2.5-flash",
                            structured_extraction: {
                                product_category: "metals",
                                product_name: "GI Pipes",
                                diameter: "2-inch",
                                quantity: 100,
                                unit: "meters",
                                grade: "Grade B"
                            },
                            status: "inquiry_created",
                            inquiry_id: "inq_4d2bb781"
                        }
                    },
                    {
                        sender: "supplier",
                        text: "<b>[Supplier Response]</b><br>Quoting Rs. 420/meter for 100m GI pipes 2-inch Grade B. Ready to ship tomorrow.",
                        activeNodes: ["node-supplier", "node-wa", "node-webhook"],
                        payload: {
                            event: "supplier_quote_webhook",
                            direction: "inbound",
                            from: "919944332211",
                            shop: "Apex Metal Corporation",
                            inquiry_ref: "YQ-4D2BB7",
                            quote: {
                                price: 420.00,
                                currency: "INR",
                                unit: "meter",
                                delivery_days: 1,
                                stock_status: "ready"
                            }
                        }
                    },
                    {
                        sender: "agent",
                        text: "<b>[Quote Received]</b><br>Best quote:<br>• Price: Rs. 420 / meter<br>• Availability: Ready stock (dispatch tomorrow)<br><br>Reply with <b>Confirm</b> to approve and receive the invoice.",
                        activeNodes: ["node-run", "node-vertex", "node-wa", "node-buyer"],
                        payload: {
                            action: "send_whatsapp_message",
                            recipient: "919876543210",
                            template_name: "buyer_quote_summary",
                            message_parameters: {
                                body: "Best quote:\\n• Price: Rs. 420 / meter\\n• Availability: Ready stock",
                                button: "Confirm"
                            }
                        }
                    },
                    {
                        sender: "buyer",
                        text: "Confirm",
                        activeNodes: ["node-buyer", "node-wa", "node-webhook"],
                        payload: {
                            event: "inbound_whatsapp_message",
                            direction: "inbound",
                            from: "919876543210",
                            type: "button_reply",
                            button_payload: "Confirm"
                        }
                    },
                    {
                        sender: "agent",
                        text: "Order placed! Apex Metal Corporation is preparing the shipment. Reference: <b>#INQ-10842</b>. Pro-forma invoice will follow shortly.",
                        activeNodes: ["node-webhook", "node-run", "node-db", "node-tasks", "node-wa", "node-buyer"],
                        payload: {
                            action: "finalize_order",
                            inquiry_id: "inq_4d2bb781",
                            status: "order_booked",
                            reference: "INQ-10842",
                            triggered_tasks: ["create_proforma_invoice", "notify_logistics"]
                        }
                    }
                ]
            },
            fabrication: {
                name: "Mild Steel Brackets Fabrication",
                messages: [
                    {
                        sender: "buyer",
                        text: "Can anyone fabricate 50 custom mild steel brackets based on a CAD drawing?",
                        activeNodes: ["node-buyer", "node-wa", "node-webhook"],
                        payload: {
                            event: "inbound_whatsapp_message",
                            direction: "inbound",
                            from: "919876543210",
                            profile_name: "Krishn Panchal",
                            message_id: "wamid.HBgLOTE5ODc2NTQzMjEwFQIAERgSMjk4Q0M1Nzg5NkMyNDk2Q0FC==",
                            timestamp: 1781109114,
                            type: "text",
                            body: "Can anyone fabricate 50 custom mild steel brackets based on a CAD drawing?"
                        }
                    },
                    {
                        sender: "agent",
                        text: "Parsed requirement:<br>• <b>Service:</b> Custom Fabrication<br>• <b>Material:</b> Mild Steel<br>• <b>Qty:</b> 50 brackets<br><br>⚠️ <b>Missing Specification:</b> CAD Drawing link is required to quote. Please reply with the drawing URL or share the file link.",
                        activeNodes: ["node-webhook", "node-run", "node-vertex", "node-db", "node-wa", "node-buyer"],
                        payload: {
                            action: "parse_inquiry_intent",
                            agent: "InquiryExtractorAgent",
                            status: "missing_specs",
                            missing_fields: ["cad_drawing_url"],
                            prompt_buyer_for_fields: true
                        }
                    },
                    {
                        sender: "buyer",
                        text: "Here is the drawing link: yaar.buzz/dwg/bracket-9",
                        activeNodes: ["node-buyer", "node-wa", "node-webhook"],
                        payload: {
                            event: "inbound_whatsapp_message",
                            direction: "inbound",
                            from: "919876543210",
                            body: "Here is the drawing link: yaar.buzz/dwg/bracket-9"
                        }
                    },
                    {
                        sender: "agent",
                        text: "CAD drawing received and validated. Routing to verified mild steel fabrication shops.",
                        activeNodes: ["node-webhook", "node-run", "node-vertex", "node-db"],
                        payload: {
                            action: "update_inquiry_specs",
                            added_specs: {
                                cad_drawing_url: "https://yaar.buzz/dwg/bracket-9"
                            },
                            status: "ready_to_route",
                            routed_suppliers: 3
                        }
                    },
                    {
                        sender: "supplier",
                        text: "<b>[Supplier Response]</b><br>We can fabricate 50 mild steel brackets for Rs. 350 each. 7 days lead time.",
                        activeNodes: ["node-supplier", "node-wa", "node-webhook"],
                        payload: {
                            event: "supplier_quote_webhook",
                            direction: "inbound",
                            from: "919922110033",
                            shop: "Dynamic Fabricators",
                            quote: {
                                price: 350.00,
                                unit: "piece",
                                delivery_days: 7
                            }
                        }
                    },
                    {
                        sender: "agent",
                        text: "<b>[Quote Received]</b><br>Best fabrication quote:<br>• Price: Rs. 350 / unit<br>• Delivery: 7 days<br><br>Reply with <b>Confirm</b> to approve fabrication start.",
                        activeNodes: ["node-run", "node-wa", "node-buyer"],
                        payload: {
                            action: "send_whatsapp_message",
                            recipient: "919876543210",
                            message_parameters: {
                                body: "Best fabrication quote:\\n• Price: Rs. 350 / unit\\n• Delivery: 7 days",
                                button: "Confirm"
                            }
                        }
                    },
                    {
                        sender: "buyer",
                        text: "Confirm",
                        activeNodes: ["node-buyer", "node-wa", "node-webhook"],
                        payload: {
                            event: "inbound_whatsapp_message",
                            direction: "inbound",
                            from: "919876543210",
                            type: "button_reply",
                            button_payload: "Confirm"
                        }
                    },
                    {
                        sender: "agent",
                        text: "Fabrication order confirmed! Booking reference: <b>#INQ-77291</b>. Dynamic Fabricators has scheduled fabrication.",
                        activeNodes: ["node-webhook", "node-run", "node-db", "node-tasks", "node-wa", "node-buyer", "node-supplier"],
                        payload: {
                            action: "finalize_order",
                            inquiry_id: "inq_77291",
                            status: "order_booked",
                            reference: "INQ-77291"
                        }
                    }
                ]
            }
        };

        const chatArea = document.getElementById('waChatArea');
        const terminalCode = document.getElementById('terminalCode');
        const simulatedLabel = document.getElementById('simulatingLabel');
        const waStatus = document.getElementById('waStatus');

        let currentScenario = 'fasteners';
        let currentStep = 0;
        let animationTimer = null;

        function syntaxHighlight(json) {
            if (typeof json != 'string') {
                json = JSON.stringify(json, undefined, 2);
            }
            json = json.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
            return json.replace(/("(\\u[a-zA-Z0-9]{4}|\\[^u]|[^\\"])*"(\s*:)?|\b(true|false|null)\b|-?\d+(?:\.\d*)?(?:[eE][+-]?\d+)?)/g, function (match) {
                var cls = 'number';
                if (/^"/.test(match)) {
                    if (/:$/.test(match)) {
                        cls = 'key';
                    } else {
                        cls = 'string';
                    }
                } else if (/true|false/.test(match)) {
                    cls = 'boolean';
                } else if (/null/.test(match)) {
                    cls = 'null';
                }
                return '<span class="' + cls + '">' + match + '</span>';
            });
        }

        function clearHighlights() {
            document.querySelectorAll('.flow-node').forEach(node => node.classList.remove('active'));
            document.querySelectorAll('.flow-arrow').forEach(arrow => arrow.classList.remove('active'));
        }

        function highlightNodes(nodeList) {
            clearHighlights();
            nodeList.forEach(nodeId => {
                const node = document.getElementById(nodeId);
                if (node) node.classList.add('active');
            });
            const flowOrder = ["node-buyer", "node-wa", "node-webhook", "node-run", "node-vertex", "node-db", "node-tasks", "node-supplier"];
            for (let i = 0; i < flowOrder.length - 1; i++) {
                if (nodeList.includes(flowOrder[i]) && nodeList.includes(flowOrder[i+1])) {
                    const arrow = document.getElementById(`arrow-${i+1}`);
                    if (arrow) arrow.classList.add('active');
                }
            }
        }

        function scrollChat() {
            chatArea.scrollTop = chatArea.scrollHeight;
        }

        function playScenario(scenarioKey) {
            if (animationTimer) {
                clearTimeout(animationTimer);
            }

            currentScenario = scenarioKey;
            currentStep = 0;
            chatArea.innerHTML = '';
            
            document.querySelectorAll('.scenario-btn').forEach(btn => btn.classList.remove('active'));
            document.getElementById(`btn-${scenarioKey}`).classList.add('active');
            
            simulatedLabel.innerText = `Simulating: ${scenarios[scenarioKey].name}`;
            
            runStep();
        }

        function runStep() {
            const scenario = scenarios[currentScenario];
            if (currentStep >= scenario.messages.length) {
                animationTimer = setTimeout(() => {
                    playScenario(currentScenario);
                }, 7000);
                return;
            }

            const message = scenario.messages[currentStep];
            
            highlightNodes(message.activeNodes);

            terminalCode.innerHTML = syntaxHighlight(message.payload);
            document.getElementById('terminalBody').scrollTop = 0;

            if (message.sender === 'agent') {
                waStatus.innerText = 'typing...';
                const typingBubble = document.createElement('div');
                typingBubble.className = 'typing-indicator';
                typingBubble.id = 'typingBubble';
                typingBubble.innerHTML = '<span></span><span></span><span></span>';
                chatArea.appendChild(typingBubble);
                scrollChat();

                animationTimer = setTimeout(() => {
                    const typing = document.getElementById('typingBubble');
                    if (typing) typing.remove();
                    
                    waStatus.innerText = 'online';
                    appendMessageBubble(message);
                    currentStep++;
                    animationTimer = setTimeout(runStep, 3500);
                }, 1200);
            } else {
                appendMessageBubble(message);
                currentStep++;
                animationTimer = setTimeout(runStep, 3500);
            }
        }

        function appendMessageBubble(message) {
            const bubble = document.createElement('div');
            bubble.className = `chat-bubble bubble-${message.sender}`;
            bubble.innerHTML = message.text;
            
            const time = document.createElement('span');
            time.className = 'bubble-time';
            const now = new Date();
            time.innerText = now.getHours().toString().padStart(2, '0') + ':' + now.getMinutes().toString().padStart(2, '0');
            bubble.appendChild(time);
            
            chatArea.appendChild(bubble);
            scrollChat();
        }

        window.addEventListener('load', () => {
            playScenario('fasteners');
        });
    </script>
    <footer>
        Yaar Platform Backend Console. Learn more at <a href="https://yaar.buzz" target="_blank">yaar.buzz</a>.
    </footer>
</body>
</html>"""
        return HTMLResponse(content=html_content)

    @app.get("/health", tags=["system"])
    @app.get("/healthz", tags=["system"])
    async def healthz() -> dict[str, str]:
        # Lightweight health check for Docker/local tunnel verification.
        return {"status": "ok", "service": settings.app_name}

    @app.get("/readyz", tags=["system"])
    async def readyz():
        try:
            async with engine.connect() as connection:
                await connection.execute(text("SELECT 1"))
        except Exception:
            return JSONResponse({"status": "not_ready"}, status_code=503)
        return {"status": "ready", "service": settings.app_name}

    return app


app = create_app()
