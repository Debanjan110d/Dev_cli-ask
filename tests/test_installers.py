"""Tests for the short /win and /sh cross-platform installer endpoints."""

from __future__ import annotations

from fastapi.testclient import TestClient

from backend.knowledge import KnowledgeRetriever
from backend.main import create_app
from backend.router import ProviderRouter


class _EmptyRetriever(KnowledgeRetriever):
    async def retrieve(self, subject: str):
        return None


def test_windows_and_posix_installer_endpoints(backend_settings):
    app = create_app(
        settings=backend_settings,
        router=ProviderRouter([]),
        knowledge_retriever=_EmptyRetriever(),
    )
    with TestClient(app) as client:
        win = client.get(
            "/win",
            headers={
                "x-forwarded-proto": "https",
                "x-forwarded-host": "dev-cli-ask.vercel.app",
            },
        )
        assert win.status_code == 200
        assert "text/plain" in win.headers["content-type"]
        assert "https://dev-cli-ask.vercel.app" in win.text
        assert "/artifact/ask-cli.zip" in win.text
        assert "/artifact/ask-cli.sha256" in win.text
        assert "SHA256" in win.text
        assert "pip install" not in win.text
        assert "AIzaSy" not in win.text
        assert "pro1bro1" not in win.text

        sh = client.get(
            "/sh",
            headers={
                "x-forwarded-proto": "https",
                "x-forwarded-host": "dev-cli-ask.vercel.app",
            },
        )
        assert sh.status_code == 200
        assert "text/plain" in sh.headers["content-type"]
        assert sh.text.startswith("#!/usr/bin/env sh")
        assert "https://dev-cli-ask.vercel.app" in sh.text
        assert "/artifact/ask-cli.zip" in sh.text
        assert "/artifact/ask-cli.sha256" in sh.text
        assert "pip install" not in sh.text
        assert "AIzaSy" not in sh.text
        assert "pro1bro1" not in sh.text
