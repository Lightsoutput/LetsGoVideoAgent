from uuid import uuid4

from fastapi.testclient import TestClient

from lets_go_video_agent.fixtures import DEMO_VIDEO_ID


def test_health_and_demo_video(client: TestClient) -> None:
    assert client.get("/api/v1/health/live").json()["status"] == "ok"
    response = client.get("/api/v1/videos")
    assert response.status_code == 200
    assert response.json()["items"][0]["id"] == str(DEMO_VIDEO_ID)


def test_ssrf_private_address_is_rejected(client: TestClient) -> None:
    response = client.post(
        "/api/v1/videos/imports",
        json={"url": "http://127.0.0.1/private.mp4", "rights_confirmed": True},
    )
    assert response.status_code == 422
    assert response.json()["code"] == "unsafe_source_url"


def test_public_bilibili_url_can_be_registered_metadata_only(client: TestClient) -> None:
    response = client.post(
        "/api/v1/videos/imports",
        json={
            "url": "https://www.bilibili.com/video/BV1g441147Lc/",
            "title": "人工评测候选",
            "rights_confirmed": False,
        },
    )
    assert response.status_code == 202
    data = response.json()
    assert data["source"]["kind"] == "web"
    assert data["current_stage"] == "metadata_only_waiting_for_rights_confirmation"

    repeated = client.post(
        "/api/v1/videos/imports",
        json={
            "url": "https://www.bilibili.com/video/BV1g441147Lc/?from=another-page",
            "rights_confirmed": False,
        },
    )
    assert repeated.status_code == 202
    assert repeated.json()["id"] == data["id"]


def test_confirmed_web_import_creates_processing_run(client: TestClient) -> None:
    response = client.post(
        "/api/v1/videos/imports",
        json={
            "url": "https://www.bilibili.com/video/BV1g441147Lc/",
            "rights_confirmed": True,
        },
    )
    assert response.status_code == 202
    video_id = response.json()["id"]
    run = client.get(f"/api/v1/videos/{video_id}/processing")
    assert run.status_code == 200
    assert run.json()["video_id"] == video_id


def test_global_range_moment_and_frame_questions(client: TestClient) -> None:
    cases = [
        ("global", {"kind": "global"}),
        ("range", {"kind": "range", "time_range": {"start_ms": 60_000, "end_ms": 110_000}}),
        ("moment", {"kind": "moment", "timestamp_ms": 70_000, "context_window_ms": 10_000}),
        ("frame", {"kind": "frame", "timestamp_ms": 70_000}),
    ]
    for label, target in cases:
        response = client.post(
            f"/api/v1/videos/{DEMO_VIDEO_ID}/questions",
            json={"query": f"测试 {label} 范围发生了什么", "target": target},
        )
        assert response.status_code == 200, response.text
        answer = response.json()
        assert answer["status"] == "answered"
        assert answer["citations"]
        assert answer["trace_id"]

    frame_answer = response.json()
    assert any(item["snapshot_url"] for item in frame_answer["citations"])


def test_forced_web_answer_fails_clearly_when_search_mcp_is_disabled(
    client: TestClient,
) -> None:
    response = client.post(
        f"/api/v1/videos/{DEMO_VIDEO_ID}/questions",
        json={
            "query": "联网补充这个概念的最新背景",
            "target": {"kind": "global"},
            "use_web_search": True,
        },
    )

    assert response.status_code == 503
    assert response.json()["code"] == "external_service_unavailable"
    assert "Search MCP" in response.json()["detail"]


def test_agent_trace_contains_public_steps_not_chain_of_thought(client: TestClient) -> None:
    requested_trace_id = str(uuid4())
    answer = client.post(
        f"/api/v1/videos/{DEMO_VIDEO_ID}/questions",
        json={
            "query": "视频主要讲了什么？",
            "target": {"kind": "global"},
            "trace_id": requested_trace_id,
        },
    ).json()
    assert answer["trace_id"] == requested_trace_id
    trace = client.get(f"/api/v1/agent-runs/{answer['trace_id']}")
    assert trace.status_code == 200
    data = trace.json()
    assert data["status"] == "completed"
    assert data["usage"]["tool_calls"] >= 1
    assert all("thought" not in step for step in data["steps"])

    events = client.get(f"/api/v1/agent-runs/{answer['trace_id']}/trace")
    assert events.status_code == 200
    event_items = events.json()["items"]
    assert event_items[0]["event_type"] == "agent.started"
    assert event_items[-1]["event_type"] == "workflow.completed"
    assert any(item["event_type"] == "tool.called" for item in event_items)
    assert all("prompt" not in item["attributes"] for item in event_items)

    unified_events = client.get(f"/api/v1/traces/{answer['trace_id']}")
    assert unified_events.status_code == 200
    assert unified_events.json()["items"] == event_items


def test_v1_understanding_and_usage_read_models_are_available(client: TestClient) -> None:
    semantic = client.get(f"/api/v1/videos/{DEMO_VIDEO_ID}/semantic-events")
    narrative = client.get(f"/api/v1/videos/{DEMO_VIDEO_ID}/narrative-context")
    usage = client.get("/api/v1/observability/usage")

    assert semantic.status_code == 200
    assert semantic.json() == {"video_id": str(DEMO_VIDEO_ID), "items": []}
    assert narrative.status_code == 200
    assert narrative.json() == {"video_id": str(DEMO_VIDEO_ID), "context": None}
    assert usage.status_code == 200
    assert usage.json()["call_count"] == 0
    assert usage.json()["total_cost_cny"] == "0"


def test_p1_system_observability_exposes_safe_harness_and_mcp_status(
    client: TestClient,
) -> None:
    response = client.get("/api/v1/observability/system")

    assert response.status_code == 200
    data = response.json()
    assert data["harness"]["max_steps"] >= 1
    assert data["harness"]["registered_tools"] == ["inspect_frame", "search_timeline"]
    assert data["mcp"]["status"] == "disabled"
    assert data["repository"] == "memory"
    assert all(route["configured"] for route in data["models"])
    assert "api_key" not in response.text.lower()


def test_skill_studio_publish_binding_and_runtime_trace(client: TestClient) -> None:
    generated = client.post(
        "/api/v1/skills/generate",
        json={
            "video_ids": [str(DEMO_VIDEO_ID)],
            "goal": "理解游戏攻略的步骤、画面状态和专业术语",
            "display_name": "游戏攻略理解",
        },
    )
    assert generated.status_code == 201, generated.text
    detail = generated.json()
    skill_id = detail["skill"]["id"]
    version = detail["versions"][0]
    assert version["status"] == "draft"
    assert version["validation"]["valid"] is True

    published = client.post(f"/api/v1/skills/{skill_id}/versions/1/publish")
    assert published.status_code == 200, published.text

    suggested = client.post(
        "/api/v1/script-title-suggestions",
        json={"skill_id": skill_id, "skill_version": 1, "idea": "Zc 和朋友去海边露营"},
    )
    assert suggested.status_code == 200, suggested.text
    assert suggested.json()["items"]
    assert suggested.json()["references"]
    assert published.json()["skill"]["active_version"] == 1

    bound = client.post(
        f"/api/v1/skills/{skill_id}/bindings",
        json={"video_ids": [str(DEMO_VIDEO_ID)]},
    )
    assert bound.status_code == 200
    assert str(DEMO_VIDEO_ID) in bound.json()["bound_video_ids"]

    answer = client.post(
        f"/api/v1/videos/{DEMO_VIDEO_ID}/questions",
        json={"query": "这类攻略应该怎样理解？", "target": {"kind": "global"}},
    )
    assert answer.status_code == 200, answer.text
    assert answer.json()["skill_name"] == "游戏攻略理解"
    trace = client.get(f"/api/v1/traces/{answer.json()['trace_id']}").json()["items"]
    assert any(item["event_type"] == "skill.loaded" for item in trace)
    assert any(item["event_type"] == "skill.validated" for item in trace)


def test_skill_can_regenerate_from_selected_samples(client: TestClient) -> None:
    generated = client.post(
        "/api/v1/skills/generate",
        json={
            "video_ids": [str(DEMO_VIDEO_ID)],
            "goal": "验证类别内容、画面与叙事规律",
            "display_name": "重生成测试 Skill",
        },
    )
    assert generated.status_code == 201, generated.text
    detail = generated.json()
    skill_id = detail["skill"]["id"]
    regenerated = client.post(
        f"/api/v1/skills/{skill_id}/regenerate",
        json={"video_ids": [str(DEMO_VIDEO_ID)]},
    )
    assert regenerated.status_code == 201, regenerated.text
    versions = regenerated.json()["versions"]
    assert versions[0]["version"] == 2
    assert versions[0]["parent_version"] == 1
    assert versions[0]["sample_video_ids"] == [str(DEMO_VIDEO_ID)]


def test_v11_script_studio_runs_a13_to_a15_and_exports(client: TestClient) -> None:
    generated = client.post(
        "/api/v1/skills/generate",
        json={
            "video_ids": [str(DEMO_VIDEO_ID)],
            "goal": "提炼故事视频的叙事、口播和画面规律",
            "display_name": "故事脚本 Skill",
        },
    )
    assert generated.status_code == 201, generated.text
    skill_id = generated.json()["skill"]["id"]
    published = client.post(f"/api/v1/skills/{skill_id}/versions/1/publish")
    assert published.status_code == 200, published.text

    created = client.post(
        "/api/v1/script-projects",
        json={
            "title": "消失的外卖地址",
            "video_title": "海边露营的意外来客",
            "idea": "一个外卖员发现订单地址根本不存在",
            "skill_id": skill_id,
            "skill_version": 1,
            "brief": {
                "platform": "B站",
                "target_duration_seconds": 180,
                "goal": "讲一个有反转的短故事",
                "audience": "泛兴趣用户",
                "tone": "轻松",
                "format": "单人口播",
                "creativity": "balanced",
                "max_tokens": 20_000,
                "max_cost_usd": 1,
            },
        },
    )
    assert created.status_code == 201, created.text
    project_id = created.json()["project"]["id"]
    # 软预算被系统 Harness 上限收紧，不能由前端放大。
    assert created.json()["project"]["brief"]["max_tokens"] == 12_000
    assert created.json()["project"]["brief"]["max_cost_usd"] == 0.1

    renamed = client.patch(
        f"/api/v1/script-projects/{project_id}",
        json={"video_title": "外卖地址消失以后"},
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["project"]["title"] == "消失的外卖地址"
    assert renamed.json()["project"]["video_title"] == "外卖地址消失以后"

    outlined = client.post(f"/api/v1/script-projects/{project_id}/outline")
    assert outlined.status_code == 200, outlined.text
    assert outlined.json()["drafts"][0]["status"] == "outline"
    assert outlined.json()["drafts"][0]["version"] == 0
    assert outlined.json()["drafts"][0]["outline"]

    outline = outlined.json()["drafts"][0]["outline"]
    outline[0]["user_note"] = "这一段让冲突更早出现"
    updated_outline = client.patch(
        f"/api/v1/script-projects/{project_id}/outline",
        json={"outline": outline, "overall_note": "角色关系要落到具体台词"},
    )
    assert updated_outline.status_code == 200, updated_outline.text
    assert updated_outline.json()["drafts"][0]["overall_note"] == "角色关系要落到具体台词"

    revised_outline = client.post(
        f"/api/v1/script-projects/{project_id}/outline/revise",
        json={},
    )
    assert revised_outline.status_code == 200, revised_outline.text
    revised_outline_draft = revised_outline.json()["drafts"][0]
    assert revised_outline_draft["overall_note"] == ""
    assert all(not item["user_note"] for item in revised_outline_draft["outline"])
    assert revised_outline_draft["outline"][0]["purpose"] != outline[0]["purpose"]
    outline = revised_outline_draft["outline"]

    drafted = client.post(
        f"/api/v1/script-projects/{project_id}/drafts",
        json={"instruction": None},
    )
    assert drafted.status_code == 200, drafted.text
    workspace = drafted.json()
    latest = workspace["drafts"][0]
    assert latest["version"] == 1
    assert latest["blocks"]
    assert len(latest["blocks"]) > len(outline)
    assert latest["blocks"][0]["shot_type"]
    assert latest["blocks"][0]["camera_movement"]
    assert all(
        block["outline_section_index"] in {item["index"] for item in outline}
        for block in latest["blocks"]
    )
    assert all(
        previous["end_seconds"] == current["start_seconds"]
        for previous, current in zip(latest["blocks"], latest["blocks"][1:], strict=False)
    )
    dialogue = "\n".join(block["narration_or_dialogue"] for block in latest["blocks"])
    assert all("：" in line for line in dialogue.splitlines() if line.strip())
    assert not any(
        marker in dialogue
        for marker in ("修改意见", "修改要求", "本版按", "按第一人称", "围绕“")
    )
    assert latest["validation"]["overall_score"] >= 75
    assert [item["number"] for item in workspace["agents"]] == ["A13", "A14", "A15"]
    trace = client.get(f"/api/v1/traces/{latest['trace_id']}").json()["items"]
    assert {item["agent_id"] for item in trace} >= {
        "script_writer",
        "script_reviewer",
    }

    markdown = client.get(f"/api/v1/script-projects/{project_id}/drafts/1/export?format=markdown")
    assert markdown.status_code == 200
    assert "口播/对白" in markdown.text
    assert "景别" in markdown.text
    assert "运镜" in markdown.text

    blocks = latest["blocks"]
    too_many_blocks = client.patch(
        f"/api/v1/script-projects/{project_id}/drafts/1",
        json={"blocks": [blocks[0]] * 41},
    )
    assert too_many_blocks.status_code == 422
    unknown_section = [dict(item) for item in blocks]
    unknown_section[0]["outline_section_index"] = 999
    invalid_section = client.patch(
        f"/api/v1/script-projects/{project_id}/drafts/1",
        json={"blocks": unknown_section},
    )
    assert invalid_section.status_code == 422
    blocks[0]["narration_or_dialogue"] = "南山：先别急，我们把地址再核对一次。"
    saved = client.patch(
        f"/api/v1/script-projects/{project_id}/drafts/1",
        json={"blocks": blocks},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["drafts"][0]["blocks"][0]["narration_or_dialogue"].startswith("南山：")

    revised = client.post(
        f"/api/v1/script-projects/{project_id}/drafts",
        json={"instruction": "强化结尾的角色回收"},
    )
    assert revised.status_code == 200, revised.text
    assert revised.json()["drafts"][0]["version"] == 2
    deleted = client.delete(f"/api/v1/script-projects/{project_id}/drafts/2")
    assert deleted.status_code == 200, deleted.text
    assert [item["version"] for item in deleted.json()["drafts"]] == [1, 0]

    locked = client.post("/api/v1/skills/batch-delete", json={"skill_ids": [skill_id]})
    assert locked.status_code == 422
    assert "脚本项目锁定" in locked.json()["detail"]
    assert client.delete(f"/api/v1/script-projects/{project_id}").status_code == 204
    assert (
        client.post("/api/v1/skills/batch-delete", json={"skill_ids": [skill_id]}).status_code
        == 204
    )


def test_skill_batch_delete_removes_selected_skills(client: TestClient) -> None:
    skill_ids = []
    for name in ("批量删除一", "批量删除二"):
        generated = client.post(
            "/api/v1/skills/generate",
            json={
                "video_ids": [str(DEMO_VIDEO_ID)],
                "goal": "验证 Skill 批量删除接口",
                "display_name": name,
            },
        )
        assert generated.status_code == 201, generated.text
        skill_ids.append(generated.json()["skill"]["id"])

    deleted = client.post(
        "/api/v1/skills/batch-delete",
        json={"skill_ids": skill_ids},
    )
    assert deleted.status_code == 204, deleted.text
    listed_ids = {item["id"] for item in client.get("/api/v1/skills").json()["items"]}
    assert not listed_ids.intersection(skill_ids)


def test_skill_project_accepts_multiple_urls_and_exposes_team_workspace(
    client: TestClient,
) -> None:
    created = client.post(
        "/api/v1/skill-projects",
        json={
            "name": "Zc故事",
            "goal": "理解故事视频的叙事结构、人物关系和画面线索",
            "description": "用于积累同类视频样本",
        },
    )
    assert created.status_code == 201, created.text
    project_id = created.json()["project"]["id"]

    added = client.post(
        f"/api/v1/skill-projects/{project_id}/videos",
        json={
            "urls": [
                "https://www.bilibili.com/video/BV1g441147Lc/",
                "https://www.bilibili.com/video/BV1xx411c7mD/",
            ],
            "rights_confirmed": False,
        },
    )
    assert added.status_code == 202, added.text
    workspace = added.json()
    assert len(workspace["items"]) == 2
    assert len(workspace["agents"]) >= 7
    assert all(item["status"] == "importing" for item in workspace["items"])

    listed = client.get("/api/v1/skill-projects")
    assert listed.status_code == 200
    assert listed.json()["items"][0]["name"] == "Zc故事"
