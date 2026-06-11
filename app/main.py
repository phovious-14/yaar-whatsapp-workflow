from fastapi import FastAPI

from app.api.router import api_router
from app.core.config import settings
from app.core.logging import configure_logging


def run_migrations() -> None:
    import os
    if os.getenv("APP_ENV") == "production":
        import alembic.config
        import alembic.command
        import structlog

        logger = structlog.get_logger(__name__)
        logger.info("production_env_detected_running_migrations")
        try:
            alembic_cfg = alembic.config.Config("alembic.ini")
            alembic.command.upgrade(alembic_cfg, "head")
            logger.info("migrations_completed_successfully")
        except Exception as e:
            logger.exception("migrations_failed", error=str(e))


def create_app() -> FastAPI:
    # Configure JSON logs before routes start handling webhook traffic.
    configure_logging()

    # Run database migrations on startup in production
    run_migrations()

    # Keep the app factory small so tests and workers can import it safely.
    app = FastAPI(title=settings.app_name, version="0.1.0")
    app.include_router(api_router, prefix=settings.api_v1_prefix)



    # Mount admin panel pages and api routes at root level
    from app.api.routes.admin import router as admin_router
    app.include_router(admin_router)

    from fastapi.responses import HTMLResponse

    @app.get("/", response_class=HTMLResponse, tags=["system"])
    async def root_page():
        html_content = r"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Yaar B2B Sourcing Agent - Backend Console</title>
    <meta name="description" content="The FastAPI backend engine powering Yaar's WhatsApp-first B2B sourcing coordinator. Integrated with Meta Webhooks, Vertex AI, and Cloud Run.">
    <link href="https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@300;400;500;600;700&family=Outfit:wght@400;500;600;700;800&family=Fira+Code:wght@400;500&display=swap" rel="stylesheet">
    <style>
        :root {
            --bg-color: #060913;
            --card-bg: rgba(13, 20, 38, 0.45);
            --card-border: rgba(255, 255, 255, 0.06);
            --accent-green: #25D366;
            --accent-neon-green: #00f5a0;
            --accent-cyan: #00d9f5;
            --accent-purple: #a855f7;
            --text-primary: #ffffff;
            --text-secondary: #94a3b8;
            --text-muted: #475569;
            --terminal-bg: #090d16;
        }

        * {
            box-sizing: border-box;
            margin: 0;
            padding: 0;
        }

        body {
            font-family: 'Plus Jakarta Sans', sans-serif;
            background-color: var(--bg-color);
            background-image: 
                radial-gradient(circle at 10% 20%, rgba(0, 245, 160, 0.04) 0%, transparent 50%),
                radial-gradient(circle at 90% 80%, rgba(0, 217, 245, 0.04) 0%, transparent 50%);
            color: var(--text-primary);
            min-height: 100vh;
            display: flex;
            flex-direction: column;
            justify-content: space-between;
            overflow-x: hidden;
        }

        /* Glassmorphic Background Glows */
        body::before {
            content: '';
            position: fixed;
            top: -10%;
            left: -10%;
            width: 50%;
            height: 50%;
            background: radial-gradient(circle, rgba(0, 245, 160, 0.03) 0%, transparent 80%);
            z-index: -1;
            pointer-events: none;
        }
        body::after {
            content: '';
            position: fixed;
            bottom: -10%;
            right: -10%;
            width: 50%;
            height: 50%;
            background: radial-gradient(circle, rgba(0, 217, 245, 0.03) 0%, transparent 80%);
            z-index: -1;
            pointer-events: none;
        }

        header {
            padding: 1.5rem 2rem;
            max-width: 1300px;
            width: 100%;
            margin: 0 auto;
            display: flex;
            justify-content: space-between;
            align-items: center;
        }

        .logo-group {
            display: flex;
            align-items: center;
            gap: 0.75rem;
        }

        .logo {
            font-family: 'Outfit', sans-serif;
            font-size: 1.8rem;
            font-weight: 800;
            background: linear-gradient(135deg, var(--accent-neon-green) 0%, var(--accent-cyan) 100%);
            -webkit-background-clip: text;
            -webkit-text-fill-color: transparent;
            letter-spacing: -0.5px;
        }

        .logo-badge {
            background: rgba(37, 211, 102, 0.1);
            border: 1px solid rgba(37, 211, 102, 0.25);
            color: var(--accent-green);
            padding: 0.25rem 0.6rem;
            border-radius: 9999px;
            font-size: 0.75rem;
            font-weight: 600;
            display: flex;
            align-items: center;
            gap: 0.35rem;
        }

        .logo-badge svg {
            width: 12px;
            height: 12px;
            fill: currentColor;
        }

        .status-badge {
            display: flex;
            align-items: center;
            gap: 0.5rem;
            background: rgba(0, 217, 245, 0.08);
            border: 1px solid rgba(0, 217, 245, 0.15);
            padding: 0.5rem 1rem;
            border-radius: 9999px;
            font-size: 0.85rem;
            font-weight: 500;
            color: var(--accent-cyan);
        }

        .pulse-dot {
            width: 8px;
            height: 8px;
            background-color: var(--accent-cyan);
            border-radius: 50%;
            box-shadow: 0 0 0 0 rgba(0, 217, 245, 0.7);
            animation: pulse-cyan 1.6s infinite;
        }

        @keyframes pulse-cyan {
            0% {
                transform: scale(0.95);
                box-shadow: 0 0 0 0 rgba(0, 217, 245, 0.7);
            }
            70% {
                transform: scale(1);
                box-shadow: 0 0 0 8px rgba(0, 217, 245, 0);
            }
            100% {
                transform: scale(0.95);
                box-shadow: 0 0 0 0 rgba(0, 217, 245, 0);
            }
        }

        .live-agent-badge {
            display: inline-flex;
            align-items: center;
            gap: 0.5rem;
            background: rgba(37, 211, 102, 0.08);
            border: 1px solid rgba(37, 211, 102, 0.2);
            color: #25D366;
            padding: 0.4rem 1.1rem;
            border-radius: 9999px;
            font-size: 0.8rem;
            font-weight: 700;
            margin-bottom: 1.25rem;
            text-transform: uppercase;
            letter-spacing: 0.75px;
            box-shadow: 0 4px 12px rgba(37, 211, 102, 0.08);
        }

        .live-pulse {
            width: 8px;
            height: 8px;
            background-color: #25D366;
            border-radius: 50%;
            box-shadow: 0 0 0 0 rgba(37, 211, 102, 0.7);
            animation: pulse-green 1.6s infinite;
        }

        @keyframes pulse-green {
            0% {
                transform: scale(0.95);
                box-shadow: 0 0 0 0 rgba(37, 211, 102, 0.7);
            }
            70% {
                transform: scale(1);
                box-shadow: 0 0 0 8px rgba(37, 211, 102, 0);
            }
            100% {
                transform: scale(0.95);
                box-shadow: 0 0 0 0 rgba(37, 211, 102, 0);
            }
        }

        main {
            flex-grow: 1;
            max-width: 1300px;
            width: 100%;
            margin: 0 auto;
            padding: 0 2rem 3rem 2rem;
            display: flex;
            flex-direction: column;
            gap: 1.5rem;
        }

        .hero {
            text-align: center;
            margin-bottom: 1rem;
            background: linear-gradient(180deg, rgba(255,255,255,0.03) 0%, transparent 100%);
            padding: 2.5rem 1.5rem;
            border-radius: 20px;
            border: 1px solid var(--card-border);
            backdrop-filter: blur(10px);
        }

        .hero h1 {
            font-family: 'Outfit', sans-serif;
            font-size: 2.5rem;
            font-weight: 700;
            margin-bottom: 0.75rem;
            letter-spacing: -0.5px;
            line-height: 1.2;
            background: linear-gradient(135deg, #ffffff 50%, var(--text-secondary) 100%);
            -webkit-background-clip: text;
            -webkit-text-fill-color: transparent;
        }

        .hero p {
            font-size: 1.1rem;
            color: var(--text-secondary);
            max-width: 750px;
            margin: 0 auto;
            font-weight: 300;
            line-height: 1.6;
        }

        .hero-actions {
            display: flex;
            justify-content: center;
            align-items: center;
            gap: 1rem;
            margin-top: 1.75rem;
            margin-bottom: 0.5rem;
            flex-wrap: wrap;
        }

        .btn-whatsapp {
            display: inline-flex;
            align-items: center;
            gap: 0.5rem;
            background: linear-gradient(135deg, #25D366 0%, #1eaf53 100%);
            color: #ffffff !important;
            text-decoration: none;
            padding: 0.75rem 1.6rem;
            border-radius: 9999px;
            font-family: 'Outfit', sans-serif;
            font-weight: 600;
            font-size: 0.95rem;
            box-shadow: 0 4px 15px rgba(37, 211, 102, 0.2);
            transition: all 0.2s cubic-bezier(0.4, 0, 0.2, 1);
            cursor: pointer;
            border: none;
        }

        .btn-whatsapp:hover {
            transform: translateY(-1.5px);
            box-shadow: 0 6px 20px rgba(37, 211, 102, 0.35);
            filter: brightness(1.05);
            text-decoration: none !important;
        }

        .btn-whatsapp:active {
            transform: translateY(0.5px);
        }

        .btn-whatsapp svg {
            width: 18px;
            height: 18px;
            fill: currentColor;
        }

        .btn-secondary {
            display: inline-flex;
            align-items: center;
            gap: 0.5rem;
            background: rgba(255, 255, 255, 0.02);
            color: var(--text-secondary) !important;
            text-decoration: none;
            padding: 0.75rem 1.6rem;
            border-radius: 9999px;
            font-family: 'Outfit', sans-serif;
            font-weight: 500;
            font-size: 0.95rem;
            border: 1px solid var(--card-border);
            transition: all 0.2s cubic-bezier(0.4, 0, 0.2, 1);
            cursor: pointer;
        }

        .btn-secondary:hover {
            background: rgba(255, 255, 255, 0.05);
            color: var(--text-primary) !important;
            border-color: rgba(255, 255, 255, 0.15);
            transform: translateY(-1.5px);
            text-decoration: none !important;
        }

        .btn-secondary:active {
            transform: translateY(0.5px);
        }

        .btn-secondary svg {
            width: 16px;
            height: 16px;
            fill: currentColor;
        }

        .hero-features {
            display: flex;
            justify-content: center;
            gap: 1.5rem;
            margin-top: 1.5rem;
            flex-wrap: wrap;
        }

        .hero-feature-item {
            display: flex;
            align-items: center;
            gap: 0.5rem;
            font-size: 0.85rem;
            color: var(--text-secondary);
            background: rgba(255,255,255,0.02);
            padding: 0.4rem 0.8rem;
            border-radius: 9999px;
            border: 1px solid rgba(255,255,255,0.04);
        }

        .hero-feature-item svg {
            width: 14px;
            height: 14px;
            fill: var(--accent-neon-green);
        }

        .dashboard-grid {
            display: grid;
            grid-template-columns: 1.3fr 1fr;
            gap: 2rem;
            align-items: start;
        }

        @media (max-width: 1024px) {
            .dashboard-grid {
                grid-template-columns: 1fr;
            }
        }

        .card {
            background: var(--card-bg);
            border: 1px solid var(--card-border);
            border-radius: 20px;
            padding: 2rem;
            backdrop-filter: blur(15px);
            box-shadow: 0 20px 40px rgba(0, 0, 0, 0.4);
            display: flex;
            flex-direction: column;
            justify-content: space-between;
            position: relative;
        }

        .card-header-area {
            margin-bottom: 1.5rem;
        }

        .card-title {
            font-family: 'Outfit', sans-serif;
            font-size: 1.35rem;
            font-weight: 600;
            display: flex;
            align-items: center;
            gap: 0.75rem;
            color: var(--text-primary);
        }

        .card-subtitle {
            font-size: 0.85rem;
            color: var(--text-secondary);
            margin-top: 0.25rem;
        }

        /* Flowchart Graphic */
        .flowchart {
            background: rgba(9, 13, 22, 0.6);
            border: 1px solid rgba(255,255,255,0.04);
            border-radius: 12px;
            padding: 1.25rem 0.75rem;
            margin-bottom: 1.5rem;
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
            gap: 0.35rem;
            z-index: 2;
            transition: all 0.3s ease;
            min-width: 65px;
        }

        .flow-icon {
            width: 38px;
            height: 38px;
            border-radius: 50%;
            background: rgba(255,255,255,0.03);
            border: 1px solid rgba(255,255,255,0.06);
            display: flex;
            align-items: center;
            justify-content: center;
            font-size: 1.1rem;
            color: #64748b;
            transition: all 0.3s ease;
        }

        .flow-label {
            font-size: 0.65rem;
            color: var(--text-secondary);
            font-weight: 600;
            text-align: center;
            text-transform: uppercase;
            letter-spacing: 0.5px;
        }

        .flow-node.active .flow-icon {
            background: rgba(0, 245, 160, 0.12);
            border-color: var(--accent-neon-green);
            color: var(--accent-neon-green);
            box-shadow: 0 0 15px rgba(0, 245, 160, 0.3);
            transform: scale(1.1);
        }

        .flow-node.active .flow-label {
            color: var(--text-primary);
        }

        .flow-arrow {
            height: 2px;
            background: rgba(255,255,255,0.05);
            flex: 1;
            margin: 0 -5px;
            margin-top: -12px;
            position: relative;
            min-width: 15px;
        }

        .flow-arrow::after {
            content: '';
            position: absolute;
            top: 0;
            left: 0;
            width: 100%;
            height: 100%;
            background: linear-gradient(90deg, transparent, rgba(0, 245, 160, 0.8), transparent);
            animation: flow-pulse-animation 1.5s infinite linear;
            opacity: 0;
        }

        .flow-arrow.active::after {
            opacity: 1;
        }

        @keyframes flow-pulse-animation {
            0% { transform: translateX(-100%); }
            100% { transform: translateX(100%); }
        }

        /* Integration Table Control Panel */
        .integrations-panel {
            display: grid;
            grid-template-columns: 1fr 1fr;
            gap: 1rem;
            margin-bottom: 1.5rem;
        }

        @media (max-width: 640px) {
            .integrations-panel {
                grid-template-columns: 1fr;
            }
        }

        .integration-item {
            background: rgba(255,255,255,0.015);
            border: 1px solid rgba(255,255,255,0.03);
            border-radius: 10px;
            padding: 0.8rem 1rem;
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
            padding: 0.2rem 0.5rem;
            border-radius: 6px;
            font-weight: 700;
            letter-spacing: 0.25px;
            text-transform: uppercase;
        }

        .status-verified {
            background: rgba(37, 211, 102, 0.08);
            border: 1px solid rgba(37, 211, 102, 0.2);
            color: var(--accent-green);
        }

        .status-connected {
            background: rgba(0, 217, 245, 0.08);
            border: 1px solid rgba(0, 217, 245, 0.2);
            color: var(--accent-cyan);
        }

        .status-active {
            background: rgba(168, 85, 247, 0.08);
            border: 1px solid rgba(168, 85, 247, 0.2);
            color: var(--accent-purple);
        }

        /* Webhook Event Stream Terminal */
        .terminal-container {
            background: var(--terminal-bg);
            border: 1px solid rgba(255,255,255,0.06);
            border-radius: 14px;
            overflow: hidden;
            box-shadow: inset 0 0 20px rgba(0, 0, 0, 0.8);
        }

        .terminal-header {
            background: #111827;
            padding: 0.75rem 1rem;
            display: flex;
            align-items: center;
            gap: 0.4rem;
            border-bottom: 1px solid rgba(255,255,255,0.04);
        }

        .terminal-dot {
            width: 10px;
            height: 10px;
            border-radius: 50%;
        }

        .dot-close { background: #ef4444; }
        .dot-minimize { background: #eab308; }
        .dot-expand { background: #22c55e; }

        .terminal-title {
            font-family: 'Fira Code', monospace;
            font-size: 0.75rem;
            color: var(--text-secondary);
            margin-left: 0.5rem;
        }

        .terminal-badge {
            margin-left: auto;
            background: rgba(0, 245, 160, 0.1);
            border: 1px solid rgba(0, 245, 160, 0.2);
            color: var(--accent-neon-green);
            padding: 0.15rem 0.5rem;
            border-radius: 4px;
            font-size: 0.65rem;
            font-weight: 700;
            letter-spacing: 0.5px;
            text-transform: uppercase;
        }

        .terminal-body {
            padding: 1.2rem;
            height: 310px;
            overflow-y: auto;
            font-family: 'Fira Code', 'Courier New', monospace;
            font-size: 0.8rem;
            line-height: 1.4;
            color: #a9b2c3;
        }

        /* JSON syntax highlighting */
        .terminal-code .key { color: #80cbc4; }
        .terminal-code .string { color: #c3e88d; }
        .terminal-code .number { color: #f78c6c; }
        .terminal-code .boolean { color: #ffcb6b; }
        .terminal-code .null { color: #ff5370; }
        .terminal-code .comment { color: #546e7a; font-style: italic; }

        /* WhatsApp Emulator (Phone Mockup) */
        .phone-mockup {
            background: #0f1621;
            border: 12px solid #1e293b;
            border-radius: 38px;
            height: 610px;
            width: 100%;
            max-width: 360px;
            margin: 0 auto;
            display: flex;
            flex-direction: column;
            position: relative;
            box-shadow: 0 30px 60px -15px rgba(0, 0, 0, 0.8);
            overflow: hidden;
        }

        .phone-notch {
            width: 130px;
            height: 18px;
            background: #1e293b;
            position: absolute;
            top: 0;
            left: 50%;
            transform: translateX(-50%);
            border-bottom-left-radius: 12px;
            border-bottom-right-radius: 12px;
            z-index: 10;
        }

        .phone-screen {
            flex: 1;
            display: flex;
            flex-direction: column;
            background: #0b141a;
            background-image: url('https://user-images.githubusercontent.com/15075759/28719144-86dc0f70-73b1-11e7-911d-60d70fcded21.png');
            background-repeat: repeat;
            padding-top: 15px; /* Offset for notch */
            position: relative;
        }

        .wa-header {
            background: #1f2c34;
            padding: 0.6rem 0.8rem;
            display: flex;
            align-items: center;
            gap: 0.6rem;
            border-bottom: 1px solid rgba(255,255,255,0.05);
            z-index: 2;
        }

        .wa-avatar {
            width: 34px;
            height: 34px;
            border-radius: 50%;
            background: linear-gradient(135deg, var(--accent-neon-green) 0%, var(--accent-cyan) 100%);
            display: flex;
            align-items: center;
            justify-content: center;
            color: #0b0f19;
            font-weight: 800;
            font-size: 0.85rem;
            font-family: 'Outfit', sans-serif;
        }

        .wa-info {
            display: flex;
            flex-direction: column;
        }

        .wa-name {
            font-size: 0.85rem;
            font-weight: 600;
            color: #ffffff;
            display: flex;
            align-items: center;
            gap: 0.25rem;
        }

        .wa-verified {
            color: var(--accent-green);
            display: inline-flex;
            align-items: center;
        }

        .wa-verified svg {
            width: 14px;
            height: 14px;
            fill: currentColor;
        }

        .wa-status {
            font-size: 0.65rem;
            color: #8696a0;
        }

        .wa-chat-area {
            flex: 1;
            padding: 0.8rem;
            display: flex;
            flex-direction: column;
            gap: 0.6rem;
            overflow-y: auto;
            scroll-behavior: smooth;
        }

        .chat-bubble {
            max-width: 85%;
            padding: 0.55rem 0.75rem;
            border-radius: 8px;
            font-size: 0.8rem;
            line-height: 1.4;
            position: relative;
            animation: bubble-bounce 0.3s cubic-bezier(0.18, 0.89, 0.32, 1.28) forwards;
            opacity: 0;
            transform: translateY(8px);
        }

        @keyframes bubble-bounce {
            to {
                opacity: 1;
                transform: translateY(0);
            }
        }

        .bubble-buyer {
            background: #005c4b;
            color: #e9edef;
            align-self: flex-end;
            border-top-right-radius: 0;
        }

        .bubble-agent {
            background: #202c33;
            color: #e9edef;
            align-self: flex-start;
            border-top-left-radius: 0;
        }

        .bubble-supplier {
            background: #1c2b36;
            color: #e9edef;
            align-self: flex-start;
            border-top-left-radius: 0;
            border-left: 3px solid var(--accent-cyan);
        }

        .bubble-time {
            display: block;
            text-align: right;
            font-size: 0.6rem;
            color: #8696a0;
            margin-top: 0.2rem;
        }

        .wa-footer {
            background: #1f2c34;
            padding: 0.5rem 0.8rem;
            display: flex;
            align-items: center;
            gap: 0.5rem;
        }

        .wa-input-mock {
            background: #2a3942;
            border-radius: 8px;
            padding: 0.45rem 0.75rem;
            color: #8696a0;
            font-size: 0.8rem;
            flex: 1;
        }

        .wa-send-mock {
            width: 32px;
            height: 32px;
            border-radius: 50%;
            background: #00a884;
            color: white;
            display: flex;
            align-items: center;
            justify-content: center;
            font-size: 0.9rem;
        }

        /* Typing Indicator inside Chat Bubble */
        .typing-indicator {
            display: flex;
            align-items: center;
            gap: 4px;
            padding: 0.5rem 0.8rem !important;
            background: #202c33 !important;
            align-self: flex-start;
            border-radius: 8px;
            border-top-left-radius: 0;
        }

        .typing-indicator span {
            width: 6px;
            height: 6px;
            background-color: #8696a0;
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
            margin-top: 1rem;
            background: rgba(255,255,255,0.02);
            border: 1px dashed rgba(255,255,255,0.06);
            border-radius: 12px;
            padding: 1rem;
        }

        .scenarios-title {
            font-size: 0.8rem;
            font-weight: 600;
            text-transform: uppercase;
            letter-spacing: 0.5px;
            color: var(--text-secondary);
            margin-bottom: 0.6rem;
            display: flex;
            justify-content: space-between;
        }

        .scenarios-btn-group {
            display: grid;
            grid-template-columns: repeat(3, 1fr);
            gap: 0.5rem;
        }

        .scenario-btn {
            background: rgba(255,255,255,0.03);
            border: 1px solid rgba(255,255,255,0.08);
            border-radius: 8px;
            padding: 0.5rem;
            color: var(--text-secondary);
            font-size: 0.75rem;
            font-weight: 600;
            cursor: pointer;
            text-align: center;
            transition: all 0.2s ease;
        }

        .scenario-btn:hover {
            background: rgba(255,255,255,0.06);
            border-color: rgba(255,255,255,0.15);
            color: var(--text-primary);
        }

        .scenario-btn.active {
            background: linear-gradient(135deg, rgba(0, 245, 160, 0.15) 0%, rgba(0, 217, 245, 0.15) 100%);
            border-color: var(--accent-neon-green);
            color: var(--accent-neon-green);
            box-shadow: 0 0 10px rgba(0, 245, 160, 0.15);
        }

        /* Action Buttons Grid */
        .actions-group {
            display: flex;
            gap: 1rem;
            margin-top: 1rem;
        }

        .btn {
            flex: 1;
            padding: 0.8rem 1rem;
            border-radius: 10px;
            font-weight: 600;
            font-size: 0.9rem;
            text-align: center;
            text-decoration: none;
            transition: all 0.25s ease;
            cursor: pointer;
            display: inline-flex;
            align-items: center;
            justify-content: center;
            gap: 0.5rem;
        }

        .btn-whatsapp {
            background: linear-gradient(135deg, #25D366 0%, #128C7E 100%);
            color: #ffffff;
            border: none;
            box-shadow: 0 4px 15px rgba(37, 211, 102, 0.2);
        }

        .btn-whatsapp:hover {
            transform: translateY(-2px);
            box-shadow: 0 6px 20px rgba(37, 211, 102, 0.35);
        }

        .btn-secondary {
            background: rgba(255, 255, 255, 0.03);
            color: var(--text-primary);
            border: 1px solid var(--card-border);
        }

        .btn-secondary:hover {
            background: rgba(255, 255, 255, 0.06);
            border-color: rgba(255, 255, 255, 0.12);
            transform: translateY(-2px);
        }

        footer {
            padding: 2rem;
            text-align: center;
            font-size: 0.8rem;
            color: #475569;
            border-top: 1px solid rgba(255,255,255,0.04);
            max-width: 1300px;
            width: 100%;
            margin: 0 auto;
        }

        footer a {
            color: var(--accent-cyan);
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
            <div class="logo">YAAR</div>
            <div class="logo-badge">
                <svg viewBox="0 0 24 24">
                    <path d="M12 2C6.5 2 2 6.5 2 12s4.5 10 10 10 10-4.5 10-10S17.5 2 12 2zm-2 15l-5-5 1.41-1.41L10 14.17l7.59-7.59L19 8l-9 9z"/>
                </svg>
                Meta Webhook Verified
            </div>
        </div>
        <div class="status-badge">
            <span class="pulse-dot"></span>
            Gateway Operational
        </div>
    </header>

    <main>
        <div class="hero">
            <div class="live-agent-badge">
                <span class="live-pulse"></span>
                Yaar Sourcing Agent is Live on WhatsApp
            </div>
            <h1>Yaar Sourcing Agent - Backend Gateway</h1>
            <p>This serverless API service operates the Meta Webhook pipeline, database schemas, and AI agent execution for Yaar B2B sourcing pilot. It processes informal messages over WhatsApp, builds structured RFQs, matches verified suppliers, and gathers quotes in minutes.</p>
            
            <div class="hero-actions">
                <a href="https://wa.me/919213505906" target="_blank" class="btn-whatsapp">
                    <svg viewBox="0 0 24 24">
                        <path d="M12.031 2c-5.514 0-9.999 4.486-9.999 10 0 1.944.563 3.757 1.533 5.297l-1.565 5.703 5.836-1.529c1.464.846 3.167 1.329 4.981 1.329 5.514 0 10.001-4.486 10.001-10s-4.487-10-10.001-10zm0 18.067c-1.579 0-3.12-.424-4.464-1.226l-.32-.19-3.32.87.886-3.228-.209-.333c-.878-1.401-1.34-3.024-1.34-4.704 0-4.821 3.921-8.742 8.747-8.742 4.828 0 8.746 3.922 8.746 8.742 0 4.821-3.918 8.742-8.746 8.742zm4.781-6.046c-.262-.132-1.556-.768-1.797-.855-.241-.088-.417-.132-.593.132-.176.264-.679.855-.832 1.031-.153.176-.307.198-.569.066-.262-.132-1.11-.409-2.113-1.302-.782-.697-1.309-1.558-1.462-1.822-.153-.264-.016-.407.115-.538.118-.118.262-.307.394-.461.132-.153.176-.264.263-.44.088-.176.044-.33-.022-.462-.066-.132-.593-1.428-.813-1.956-.214-.517-.449-.446-.619-.455l-.527-.01c-.183 0-.481.069-.733.341-.252.272-.962.94-.962 2.29 0 1.35.98 2.652 1.117 2.84.137.188 1.928 2.945 4.671 4.13.652.282 1.162.451 1.559.577.656.208 1.252.179 1.724.108.526-.079 1.619-.662 1.848-1.301.23-.639.23-1.187.161-1.301-.069-.115-.253-.198-.515-.33z"/>
                    </svg>
                    Connect on WhatsApp
                </a>
                
                <a href="https://yaar.buzz" target="_blank" class="btn-secondary">
                    <svg viewBox="0 0 24 24">
                        <path d="M12 2C6.48 2 2 6.48 2 12s4.48 10 10 10 10-4.5 10-10S17.5 2 12 2zm1 15h-2v-6h2v6zm0-8h-2V7h2v2z"/>
                    </svg>
                    About Yaar (yaar.buzz)
                </a>
            </div>
            
            <div class="hero-features">
                <div class="hero-feature-item">
                    <svg viewBox="0 0 20 20" width="14" height="14"><path d="M10 15a5 5 0 100-10 5 5 0 000 10z"/></svg>
                    WhatsApp Business Shell
                </div>
                <div class="hero-feature-item">
                    <svg viewBox="0 0 20 20" width="14" height="14"><path d="M10 15a5 5 0 100-10 5 5 0 000 10z"/></svg>
                    Vertex AI Semantic Extraction
                </div>
                <div class="hero-feature-item">
                    <svg viewBox="0 0 20 20" width="14" height="14"><path d="M10 15a5 5 0 100-10 5 5 0 000 10z"/></svg>
                    Pub/Sub Push Asynchronous Queue
                </div>
                <div class="hero-feature-item">
                    <svg viewBox="0 0 20 20" width="14" height="14"><path d="M10 15a5 5 0 100-10 5 5 0 000 10z"/></svg>
                    Cloud Tasks Supplier Followups
                </div>
            </div>
        </div>

        <div class="dashboard-grid">
            <!-- Left Card: Dev Console & Integrations -->
            <div class="card">
                <div class="card-header-area">
                    <div class="card-title">
                        <span>🛠️</span> Pipeline Controller
                    </div>
                    <div class="card-subtitle">
                        B2B pipeline flow showing integrations during each simulation step.
                    </div>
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

                <!-- Specs Panel -->
                <div class="integrations-panel">
                    <div class="integration-item">
                        <div class="integration-info">
                            <span class="integration-name">Meta API Integration</span>
                            <span class="integration-desc">Webhook registration on Cloud Run</span>
                        </div>
                        <span class="integration-status status-verified">Verified</span>
                    </div>
                    <div class="integration-item">
                        <div class="integration-info">
                            <span class="integration-name">FastAPI Core</span>
                            <span class="integration-desc">Cloud Run serverless container</span>
                        </div>
                        <span class="integration-status status-connected">Connected</span>
                    </div>
                    <div class="integration-item">
                        <div class="integration-info">
                            <span class="integration-name">Vertex AI Model</span>
                            <span class="integration-desc">Gemini 2.5 Flash agent router</span>
                        </div>
                        <span class="integration-status status-active">Active</span>
                    </div>
                    <div class="integration-item">
                        <div class="integration-info">
                            <span class="integration-name">PostgreSQL DB</span>
                            <span class="integration-desc">Cloud SQL transactional instance</span>
                        </div>
                        <span class="integration-status status-connected">Connected</span>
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

            <!-- Right Card: WhatsApp Sourcing Emulator -->
            <div class="card">
                <div class="card-header-area">
                    <div class="card-title">
                        <span>🤖</span> Agent Simulator
                    </div>
                    <div class="card-subtitle">
                        Emulator of Yaar Agent's verified business sourcing loops.
                    </div>
                </div>

                <!-- Phone Mockup -->
                <div class="phone-mockup">
                    <div class="phone-notch"></div>
                    <div class="phone-screen">
                        <div class="wa-header">
                            <div class="wa-avatar">Y</div>
                            <div class="wa-info">
                                <span class="wa-name">
                                    Yaar Sourcing Agent
                                    <span class="wa-verified">
                                        <svg viewBox="0 0 24 24">
                                            <path d="M12 2C6.5 2 2 6.5 2 12s4.5 10 10 10 10-4.5 10-10S17.5 2 12 2zm-2 15l-5-5 1.41-1.41L10 14.17l7.59-7.59L19 8l-9 9z"/>
                                        </svg>
                                    </span>
                                </span>
                                <span class="wa-status" id="waStatus">online (verified business)</span>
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
                        <span style="color: var(--accent-neon-green); font-size: 0.75rem;" id="simulatingLabel"></span>
                    </div>
                    <div class="scenarios-btn-group">
                        <button class="scenario-btn active" onclick="playScenario('fasteners')" id="btn-fasteners">🔩 Hex Bolts</button>
                        <button class="scenario-btn" onclick="playScenario('metals')" id="btn-metals">🧪 GI Pipes</button>
                        <button class="scenario-btn" onclick="playScenario('fabrication')" id="btn-fabrication">🛠️ MS Brackets</button>
                    </div>
                </div>


            </div>
        </div>
    </main>

    <footer>
        Yaar Platform Backend Console. Deployed in GCP Project <a href="https://console.cloud.google.com/home/dashboard?project={{PROJECT_ID}}" target="_blank">{{PROJECT_ID}}</a>.
        Learn more at <a href="https://yaar.buzz" target="_blank">yaar.buzz</a>.
    </footer>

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
                        text: "Got it! I have parsed your inquiry:<br>• <b>Product:</b> SS 304 Hex Bolts<br>• <b>Size:</b> M10<br>• <b>Qty:</b> 5000 units<br>• <b>Location:</b> Mumbai<br><br>I am matching and sending this to verified suppliers now. 🔍",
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
                        text: "<b>[Quote Parsed]</b><br>Found a match! Cheapest/Fastest offer:<br>• Price: Rs. 14 / unit<br>• ETA: 5 days<br><br>Reply with <b>Confirm</b> to book this order. 📦",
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
                        text: "Order confirmed! Supplier has been notified. Booking reference generated: <b>#INQ-94829</b>. 🚀",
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
                        text: "Inquiry parsed:<br>• <b>Product:</b> GI Pipes<br>• <b>Diameter:</b> 2-inch<br>• <b>Qty:</b> 100 meters<br>• <b>Grade:</b> Grade B<br><br>Routing this to verified steel and pipe distributors now... 📡",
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
                        text: "<b>[Quote Received]</b><br>Best quote:<br>• Price: Rs. 420 / meter<br>• Availability: Ready stock (dispatch tomorrow)<br><br>Reply with <b>Confirm</b> to approve and receive the invoice. 🧾",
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
                        text: "Order placed! Apex Metal Corporation is preparing the shipment. Reference: <b>#INQ-10842</b>. Pro-forma invoice will follow shortly. 🚀",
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
                        text: "Parsed requirement:<br>• <b>Service:</b> Custom Fabrication<br>• <b>Material:</b> Mild Steel<br>• <b>Qty:</b> 50 brackets<br><br>⚠️ <b>Missing Specification:</b> CAD Drawing link is required to quote. Please reply with the drawing URL or share the file link. 📎",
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
                        text: "CAD drawing received and validated. Routing to verified mild steel fabrication shops. 🛠️",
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
                        text: "<b>[Quote Received]</b><br>Best fabrication quote:<br>• Price: Rs. 350 / unit<br>• Delivery: 7 days<br><br>Reply with <b>Confirm</b> to approve fabrication start. ⚙️",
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
                        text: "Fabrication order confirmed! Booking reference: <b>#INQ-77291</b>. Dynamic Fabricators has scheduled fabrication. 🚀",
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
            // Highlight active paths between consecutive nodes in flowchart DOM order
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
            // Cancel current animation
            if (animationTimer) {
                clearTimeout(animationTimer);
            }

            currentScenario = scenarioKey;
            currentStep = 0;
            chatArea.innerHTML = '';
            
            // Set active class on buttons
            document.querySelectorAll('.scenario-btn').forEach(btn => btn.classList.remove('active'));
            document.getElementById(`btn-${scenarioKey}`).classList.add('active');
            
            simulatedLabel.innerText = `Simulating: ${scenarios[scenarioKey].name}`;
            
            runStep();
        }

        function runStep() {
            const scenario = scenarios[currentScenario];
            if (currentStep >= scenario.messages.length) {
                // Loop scenario after delay
                animationTimer = setTimeout(() => {
                    playScenario(currentScenario);
                }, 7000);
                return;
            }

            const message = scenario.messages[currentStep];
            
            // Highlight nodes
            highlightNodes(message.activeNodes);

            // Write payload to terminal
            terminalCode.innerHTML = syntaxHighlight(message.payload);
            document.getElementById('terminalBody').scrollTop = 0;

            // Handle WhatsApp simulation typing and delivery
            if (message.sender === 'agent') {
                waStatus.innerText = 'typing...';
                // Show typing bubble
                const typingBubble = document.createElement('div');
                typingBubble.className = 'typing-indicator';
                typingBubble.id = 'typingBubble';
                typingBubble.innerHTML = '<span></span><span></span><span></span>';
                chatArea.appendChild(typingBubble);
                scrollChat();

                animationTimer = setTimeout(() => {
                    const typing = document.getElementById('typingBubble');
                    if (typing) typing.remove();
                    
                    waStatus.innerText = 'online (verified business)';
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

        // Initialize first scenario
        window.addEventListener('load', () => {
            playScenario('fasteners');
        });
    </script>
</body>
</html>"""
        html_content = html_content.replace("{{PROJECT_ID}}", settings.gcp_project_id or "yaar-498914")
        return HTMLResponse(content=html_content)

    @app.get("/healthz", tags=["system"])
    async def healthz() -> dict[str, str]:
        # Lightweight health check for Docker/local tunnel verification.
        return {"status": "ok", "service": settings.app_name}

    return app


app = create_app()
