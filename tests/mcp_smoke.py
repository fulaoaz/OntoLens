import argparse
import asyncio
import json

import httpx

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from ontolens.config import env_value


async def _ensure_candidate_id(base_url: str, source_id: str, locator: str) -> str:
    async with httpx.AsyncClient(trust_env=False, timeout=30) as api_client:
        versions_resp = await api_client.get(f"{base_url}/api/versions")
        versions_resp.raise_for_status()
        versions_data = versions_resp.json()
        candidates = versions_data.get("candidates") or []
        if candidates:
            return candidates[0]["id"]
        status_resp = await api_client.get(f"{base_url}/api/status")
        status_resp.raise_for_status()
        status_data = status_resp.json()
        csrf_token = status_data["csrf_token"]
        parent_id = status_data["active_id"]
        created_resp = await api_client.post(
            f"{base_url}/api/candidates",
            headers={"x-ontolens-token": csrf_token},
            json={
                "parent_id": parent_id,
                "requester_id": "stu03",
                "classes": ["FLAMMABLE"],
                "source_id": source_id,
                "locator": locator,
                "note": "MCP smoke synthetic candidate preview",
            },
        )
        created_resp.raise_for_status()
        return created_resp.json()["id"]


async def run(url):
    token = env_value("MCP_TOKEN", "")
    headers = {"Authorization": "Bearer " + token} if token else {}
    trimmed = url.rstrip("/")
    base_url = trimmed[:-4] if trimmed.endswith("/mcp") else trimmed
    async with httpx.AsyncClient(headers=headers, trust_env=False, timeout=30) as client, \
            streamable_http_client(url, http_client=client) as (reader, writer, session_identifier):
        async with ClientSession(reader, writer) as session:
            await session.initialize()
            available = await session.list_tools()
            expected_tools = {
                "evidence_lookup", "graph_query", "asset_recognition", "candidate_suggestions",
                "evidence_rerank_jev", "evidence_review", "decision_check", "candidate_review",
            }
            assert {tool.name for tool in available.tools} == expected_tools
            result = await session.call_tool("decision_check", {"request": {
                "request_id": "MCP-SMOKE", "requester_id": "stu03", "lot_id": "lot_eth",
                "destination_cabinet_id": "cab_flam", "quantity": 100, "unit": "mL",
                "as_of": "2026-09-23", "version_id": "demo-initial",
            }})
            assert not result.isError
            payload = json.loads(result.content[0].text)
            assert payload["decision"]["reason_code"] == "SESSION_INCOMPATIBLE"

            graph = await session.call_tool("graph_query", {
                "requester_id": "stu03", "lot_id": "lot_eth",
                "cabinet_id": "cab_flam", "version_id": "demo-initial",
            })
            assert not graph.isError
            graph_payload = json.loads(graph.content[0].text)
            assert graph_payload["version_id"] == "demo-initial"
            assert len(graph_payload["edges"]) >= 6

            reranked = await session.call_tool("evidence_rerank_jev", {"query": "stu03 授权", "version_id": "demo-initial", "limit": 5})
            assert not reranked.isError
            rerank_payload = json.loads(reranked.content[0].text)
            assert rerank_payload["status"] == "unavailable"

            lookup = await session.call_tool("evidence_lookup", {"query": "stu03", "version_id": "demo-initial"})
            assert not lookup.isError
            lookup_payload = json.loads(lookup.content[0].text)
            source_id = lookup_payload["results"][0]["id"]
            evidence = lookup_payload["results"][0]

            reviewed = await session.call_tool("evidence_rerank_jev", {
                "query": "核对这项合成陈述的来源", "version_id": "demo-initial", "limit": 1,
                "citations": [{"source_id": source_id, "locator": evidence["locator"],
                               "quote": evidence["text"], "sha256": evidence["sha256"]}],
            })
            assert not reviewed.isError
            review_payload = json.loads(reviewed.content[0].text)
            assert review_payload["citation_check"]["status"] == "passed"
            assert review_payload["status"] == "unavailable" and review_payload["request_count"] == 0

            neutral = await session.call_tool("evidence_review", {
                "query": "核对这项合成陈述的来源", "version_id": "demo-initial", "limit": 1,
                "citations": [{"source_id": source_id, "locator": evidence["locator"],
                               "quote": evidence["text"], "sha256": evidence["sha256"]}],
            })
            assert not neutral.isError
            neutral_payload = json.loads(neutral.content[0].text)
            assert neutral_payload["citation_check"]["status"] == "passed"
            assert neutral_payload["status"] == "unavailable" and neutral_payload["request_count"] == 0

            assets = await session.call_tool("asset_recognition", {"source_id": source_id})
            assert not assets.isError
            asset_payload = json.loads(assets.content[0].text)
            assert asset_payload["schema"]["version"] == "ontolens-ontology-1"

            suggestions = await session.call_tool("candidate_suggestions", {"source_id": source_id})
            assert not suggestions.isError
            suggestions_payload = json.loads(suggestions.content[0].text)
            assert suggestions_payload["source_id"] == source_id
            assert isinstance(suggestions_payload["candidates"], list)

            candidate_id = await _ensure_candidate_id(base_url, source_id, evidence["locator"])
            async with httpx.AsyncClient(trust_env=False, timeout=30) as api_client:
                active_before = (await api_client.get(f"{base_url}/api/status")).json()["active_id"]
            preview = await session.call_tool("candidate_review", {"candidate_id": candidate_id})
            assert not preview.isError
            preview_payload = json.loads(preview.content[0].text)
            assert preview_payload["candidate_id"] == candidate_id
            assert "parent_id" in preview_payload and "semantic_review" in preview_payload
            async with httpx.AsyncClient(trust_env=False, timeout=30) as api_client:
                active_after = (await api_client.get(f"{base_url}/api/status")).json()["active_id"]
            assert active_after == active_before
            print("MCP SDK smoke: PASS — all 8 tools exercised (lookup, graph, assets, suggestions, neutral/JEV offline citation checks, decision_check, candidate_review)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8765/mcp/")
    asyncio.run(run(parser.parse_args().url))
