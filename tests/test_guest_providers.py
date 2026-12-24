"""اختبارات مزوّدي الضيف المضافين: Gemini Web وDeepAI وGigaChat.
كل الطلبات تمر عبر MockTransport دون أي اتصال شبكي حقيقي."""

import json
from urllib.parse import parse_qs

import httpx
import pytest

from proxy.app import create_app
from proxy.guest_providers import (
    GEMINI_WEB_BUILD,
    GEMINI_WEB_MODELS,
    GIGA_AGENTS,
    derive_auth_session_id,
)
from proxy.providers import Providers, ProviderError

# صفحة gemini.google.com كما يقرأها البروتوكول المرجعي (توكن الإجراء + f.sid).
GEMINI_PAGE = (
    'null)]}\'\n{"bl":"boq","SID":"x"}\n'
    '{"uS02ke":"action-token-123","FdrFJe":"857-12345"}'
)
# حمولة StreamGenerate بصيغة القائمة كما في البروتوكول الفعلي:
# [1] = [cid, rid] و[4] = [[choice, [text]]].
GEMINI_PAYLOAD = [
    None,
    ["conv-web-1", "resp-web-1"],
    None,
    None,
    [["choice-web-1", ["مرحبا من Gemini Web"]]],
]
GEMINI_STREAM = (
    ")]}'\n\n"
    + json.dumps([["wrb.fr", None, json.dumps(GEMINI_PAYLOAD)]])
    + "\n"
)

GIGA_SSE = (
    'data: {"sessionId": "s-1", "contentDelta": [{"role": "ASSISTANT", "delta": "أهلا"}]}\n'
    "\n"
    'data: {"sessionId": "s-1", "contentDelta": [{"role": "ASSISTANT", "delta": " بك"}]}\n'
    "\n"
    'data: {"sessionId": "s-1", "status": "READY", "message": {"model": "GigaChat-3.5"}}\n'
    "\n"
)


def acct(provider, credential="guest-test123456"):
    return {
        "id": "test-" + provider,
        "provider": provider,
        "credential": credential,
        "settings": {},
        "catalog": {},
    }


def form(request):
    return {
        k: v[0]
        for k, v in parse_qs(request.content.decode("utf-8")).items()
    }


def router(request: httpx.Request) -> httpx.Response:
    url = request.url
    if url.host == "gemini.google.com":
        if url.path == "/":
            return httpx.Response(200, text=GEMINI_PAGE)
        if url.path.endswith("StreamGenerate"):
            return httpx.Response(200, text=GEMINI_STREAM)
    if url.host == "api.deepai.org":
        if url.path == "/hacking_is_a_serious_crime":
            return httpx.Response(200, text="رد DeepAI النصي")
        if url.path == "/api/text2img":
            if "api-key" not in request.headers:
                return httpx.Response(401, text="API key required")
            return httpx.Response(
                200, json={"output_url": "https://api.deepai.org/out/img.png"}
            )
    if url.host == "giga.chat":
        if url.path.endswith("/prelogin/login"):
            assert "X-Auth-Session-Id" in request.headers
            assert request.headers["X-Prelogin-User-Id"]
            return httpx.Response(
                200,
                json={"status": "ok"},
                headers=[("set-cookie", "_sd_user_id=user-42; Path=/")],
            )
        if "/sessions/" in url.path and url.path.endswith("/request"):
            return httpx.Response(200, text=GIGA_SSE)
    return httpx.Response(404, text="unmocked " + str(url))


def make_providers():
    return Providers(transport=httpx.MockTransport(router))


# ---------------------------------------------------------------- Gemini Web
@pytest.mark.asyncio
async def test_gemini_web_send_uses_action_token_and_model_header():
    p = make_providers()
    state = {}
    text = await p.send(
        acct("gemini-web"), "مرحبا", state, {"model": "gemini-3.5-flash"}
    )
    assert text == "مرحبا من Gemini Web"
    assert state["conversation_id"] == "conv-web-1"
    assert state["response_id"] == "resp-web-1"
    assert state["choice_id"] == "choice-web-1"


@pytest.mark.asyncio
async def test_gemini_web_request_shape_is_faithful():
    seen = {}

    def capture(request: httpx.Request) -> httpx.Response:
        seen["request"] = request
        if request.url.path.endswith("StreamGenerate"):
            return httpx.Response(200, text=GEMINI_STREAM)
        return httpx.Response(200, text=GEMINI_PAGE)

    p = Providers(transport=httpx.MockTransport(capture))
    state = {}
    await p.send(
        acct("gemini-web"), "مرحبا", state, {"model": "gemini-deep-research"}
    )
    request = seen["request"]
    assert request.headers["x-goog-ext-525001261-jspb"] == GEMINI_WEB_MODELS[1][2]
    assert request.url.params["bl"] == GEMINI_WEB_BUILD
    assert request.url.params["hl"] == "en"
    assert request.url.params["rt"] == "c"
    body = form(request)
    assert body["at"] == "action-token-123"
    inner = json.loads(body["f.req"])
    data = json.loads(inner[1])
    assert data[0][0].startswith("\n \n")
    assert "مرحبا" in data[0][0]
    assert data[1] == ["en"]


@pytest.mark.asyncio
async def test_gemini_web_continuation_sends_context_ids():
    seen = {}

    def capture(request: httpx.Request) -> httpx.Response:
        seen["request"] = request
        if request.url.path.endswith("StreamGenerate"):
            return httpx.Response(200, text=GEMINI_STREAM)
        return httpx.Response(200, text=GEMINI_PAGE)

    p = make_providers()
    p.transport = httpx.MockTransport(capture)
    state = {}
    await p.send(acct("gemini-web"), "أول", state, {})
    await p.send(acct("gemini-web"), "ثاني", state, {})
    body = form(seen["request"])
    data = json.loads(json.loads(body["f.req"])[1])
    assert data[2][0] == "conv-web-1"
    assert data[2][1] == "resp-web-1"
    assert data[2][2] == "choice-web-1"


@pytest.mark.asyncio
async def test_gemini_web_rejects_unknown_model_and_empty_reply():
    p = make_providers()
    with pytest.raises(ProviderError):
        await p.send(acct("gemini-web"), "س", {}, {"model": "not-a-model"})

    def empty(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=")]}'\n\n[]\n")

    p.transport = httpx.MockTransport(empty)
    p.guest.gemini_web_sessions.clear()
    with pytest.raises(ProviderError):
        await p.send(acct("gemini-web"), "س", {}, {})


@pytest.mark.asyncio
async def test_gemini_web_binds_session_to_conversation_state():
    """الجلسة التي أنشأت المحادثة تُحفظ مع الحالة وتُستخدم في الاستمرار؛
    Google يرفض استمرار المحادثة بجلسة مختلفة (خطأ داخلي 1097)."""
    cookies_seen = []

    def capture(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("StreamGenerate"):
            cookies_seen.append(request.headers.get("Cookie", ""))
            return httpx.Response(200, text=GEMINI_STREAM)
        return httpx.Response(
            200, text=GEMINI_PAGE, headers={"Set-Cookie": "NID=nid-1; Path=/"}
        )

    p = make_providers()
    p.transport = httpx.MockTransport(capture)
    state = {}
    await p.send(acct("gemini-web"), "أول", state, {})
    assert "_gemini_session" in state
    assert state["_gemini_session"]["cookies"]
    first_cookie = cookies_seen[0]
    await p.send(acct("gemini-web"), "ثاني", state, {})
    # الدورة الثانية تستخدم كوكيز الجلسة المرتبطة بالمحادثة نفسها.
    assert cookies_seen[1] == first_cookie


@pytest.mark.asyncio
async def test_gemini_web_legacy_state_without_bound_session_continues_same_conversation():
    """حالة قديمة بلا جلسة مربوطة تُكمل المحادثة نفسها ما دامت جلسة
    الحساب الحالية صالحة، ولا نستبدل المحادثة بمحادثة جديدة."""
    seen = []

    def capture(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("StreamGenerate"):
            seen.append(request)
            payload = [
                None,
                ["conv-legacy", "resp-new"],
                None,
                None,
                [["choice-new", ["متابعة"]]],
            ]
            return httpx.Response(
                200,
                text=")]}'\n\n"
                + json.dumps([["wrb.fr", None, json.dumps(payload)]])
                + "\n",
            )
        return httpx.Response(200, text=GEMINI_PAGE)

    p = Providers(transport=httpx.MockTransport(capture))
    state = {
        "conversation_id": "conv-legacy",
        "response_id": "resp-old",
        "choice_id": "choice-old",
    }
    text = await p.send(acct("gemini-web"), "تابع", state, {})
    assert text == "متابعة"
    data = json.loads(json.loads(form(seen[0])["f.req"])[1])
    assert data[2][:3] == ["conv-legacy", "resp-old", "choice-old"]
    assert state["conversation_id"] == "conv-legacy"
    assert state["response_id"] == "resp-new"
    assert state["choice_id"] == "choice-new"
    assert state["_gemini_session"]["at"] == "action-token-123"


@pytest.mark.asyncio
async def test_gemini_web_continuation_1097_refreshes_bound_session_same_conversation():
    """إذا رفض Google الاستمرار بخطأ 1097 نجدّد توكن الإجراء مع الحفاظ على
    كوكيز الجلسة الأصلية ونكمل محادثة Google نفسها دون تغيير معرّفها."""
    calls = {
        "page": 0,
        "stream": 0,
        "contexts": [],
        "cookies": [],
        "page_cookies": [],
    }
    error_stream = (
        ")]}'\n\n"
        + json.dumps(
            [
                [
                    "wrb.fr",
                    None,
                    None,
                    None,
                    None,
                    [
                        13,
                        None,
                        [
                            [
                                "type.googleapis.com/assistant.boq.bard.application.BardErrorInfo",
                                [1097, None],
                            ]
                        ],
                    ],
                ]
            ]
        )
        + "\n"
    )

    def stream_payload(cid, rid, choice, text):
        return (
            ")]}'\n\n"
            + json.dumps(
                [
                    [
                        "wrb.fr",
                        None,
                        json.dumps([None, [cid, rid], None, None, [[choice, [text]]]]),
                    ]
                ]
            )
            + "\n"
        )

    def capture(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/":
            calls["page"] += 1
            calls["page_cookies"].append(request.headers.get("Cookie", ""))
            return httpx.Response(
                200,
                text=GEMINI_PAGE,
                headers={"Set-Cookie": f"NID=nid-{calls['page']}; Path=/"},
            )
        if request.url.path.endswith("StreamGenerate"):
            calls["stream"] += 1
            calls["cookies"].append(request.headers.get("Cookie", ""))
            data = json.loads(json.loads(form(request)["f.req"])[1])
            calls["contexts"].append(data[2][0])
            if calls["stream"] == 1:
                return httpx.Response(
                    200, text=stream_payload("conv-web-1", "resp-1", "choice-1", "أول")
                )
            if calls["stream"] == 2:
                return httpx.Response(200, text=error_stream)
            return httpx.Response(
                200,
                text=stream_payload("conv-web-1", "resp-2", "choice-2", "استمرار"),
            )
        return httpx.Response(404, text="unmocked")

    p = Providers(transport=httpx.MockTransport(capture))
    state = {}
    await p.send(acct("gemini-web"), "أول", state, {})
    assert state["conversation_id"] == "conv-web-1"
    text = await p.send(acct("gemini-web"), "ثاني", state, {})
    assert text == "استمرار"
    # الطلبان الثاني والثالث يحملان سياق المحادثة نفسها conv-web-1.
    assert calls["contexts"] == [None, "conv-web-1", "conv-web-1"]
    # الطلب الأول بالجلسة الأصلية، ثم تجديد الصفحة بنفس الكوكيز، ثم
    # الاستمرار بالكوكيز المحدّثة.
    assert calls["cookies"][1] == "NID=nid-1"
    assert "NID=nid-1" in calls["page_cookies"][1]
    assert "NID=nid-2" in calls["cookies"][2]
    assert state["conversation_id"] == "conv-web-1"
    assert state["response_id"] == "resp-2"
    assert state["choice_id"] == "choice-2"
    assert state["_gemini_session"]["cookies"]["NID"] == "nid-2"


@pytest.mark.asyncio
async def test_gemini_web_rebuilds_context_after_session_death():
    """عند موت جلسة الإنشاء نهائيًا (1097 حتى بعد تدوير التوكن بنفس الكوكيز)
    تُعاد المحادثة بناؤها في محادثة جديدة مع سجل الحوار المحفوظ فتستمر
    فعليًا، ويُعلَّم معرف المحادثة الأصلية لإعادة توجيه الربط عند الحفظ."""
    contexts = []
    prompts = []
    page_cookies = []
    stream_count = {"n": 0}
    error_stream = (
        ")]}'\n\n"
        + json.dumps(
            [
                [
                    "wrb.fr",
                    None,
                    None,
                    None,
                    None,
                    [
                        13,
                        None,
                        [
                            [
                                "type.googleapis.com/assistant.boq.bard.application.BardErrorInfo",
                                [1097, None],
                            ]
                        ],
                    ],
                ]
            ]
        )
        + "\n"
    )

    def capture(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/":
            page_cookies.append(request.headers.get("Cookie", ""))
            return httpx.Response(
                200,
                text=GEMINI_PAGE,
                headers={"Set-Cookie": "NID=nid-new; Path=/"},
            )
        if request.url.path.endswith("StreamGenerate"):
            stream_count["n"] += 1
            data = json.loads(json.loads(form(request)["f.req"])[1])
            contexts.append(data[2][0])
            prompts.append(data[0][0])
            # المحاولتان الأوليان بسياق المحادثة الميتة تفشلان دائمًا؛
            # إعادة البناء في المحادثة الجديدة تنجح.
            if stream_count["n"] <= 2:
                return httpx.Response(200, text=error_stream)
            return httpx.Response(200, text=GEMINI_STREAM)
        return httpx.Response(404, text="unmocked")

    p = Providers(transport=httpx.MockTransport(capture))
    p.guest.gemini_web_sessions.clear()
    state = {
        "conversation_id": "conv-dead-1",
        "response_id": "resp-dead-1",
        "choice_id": "choice-dead-1",
        "gemini_web_transcript": [
            {"role": "user", "content": "ما هي عاصمة اليابان؟"},
            {"role": "assistant", "content": "طوكيو"},
        ],
        "_gemini_session": {
            "at": "dead-token-123456789",
            "sid": "857-12345",
            "cookies": {"NID": "nid-dead"},
            "build": "",
        },
    }
    text = await p.send(acct("gemini-web"), "تابع الحديث", state, {})
    assert text == "مرحبا من Gemini Web"
    # محاولتا المتابعة بسياق المحادثة الميتة ثم محاولة إعادة البناء.
    assert contexts == ["conv-dead-1", "conv-dead-1", None]
    assert "CONTINUE THE PRIOR CONVERSATION" in prompts[2]
    assert "طوكيو" in prompts[2]
    assert "تابع الحديث" in prompts[2]
    # صفحة تجديد الجلسة المرتبطة جُلبت بكوكيزها الأصلية.
    assert page_cookies[0] == "NID=nid-dead"
    # الحالة الجاهزة للدورة القادمة على المحادثة البديلة مع علم إعادة البناء.
    assert state["rebuilt_from"] == "conv-dead-1"
    assert state["conversation_id"] == "conv-web-1"
    assert state["_gemini_session"]["cookies"] == {"NID": "nid-new"}
    # سجل الحوار استوعب الدورة الجديدة (الرسالة الأصلية لا غلاف إعادة البناء).
    assert state["gemini_web_transcript"][-2]["content"] == "تابع الحديث"
    assert state["gemini_web_transcript"][-1]["content"] == "مرحبا من Gemini Web"


@pytest.mark.asyncio
async def test_gemini_web_continuation_without_session_does_not_replace_conversation():
    """إذا تعذّر استئناف المحادثة الأصلية لا نرسل رسالة في محادثة جديدة
    صامتًا؛ نُبقي المعرّفات الأصلية ونُبلغ بالخطأ."""
    contexts = []
    error_stream = (
        ")]}'\n\n"
        + json.dumps(
            [
                [
                    "wrb.fr",
                    None,
                    None,
                    None,
                    None,
                    [
                        13,
                        None,
                        [
                            [
                                "type.googleapis.com/assistant.boq.bard.application.BardErrorInfo",
                                [1097, None],
                            ]
                        ],
                    ],
                ]
            ]
        )
        + "\n"
    )

    def capture(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("StreamGenerate"):
            data = json.loads(json.loads(form(request)["f.req"])[1])
            contexts.append(data[2][0])
            return httpx.Response(200, text=error_stream)
        return httpx.Response(200, text=GEMINI_PAGE)

    p = Providers(transport=httpx.MockTransport(capture))
    p.guest.gemini_web_sessions.clear()
    state = {
        "conversation_id": "conv-legacy",
        "response_id": "resp-old",
        "choice_id": "choice-old",
    }
    with pytest.raises(ProviderError) as exc:
        await p.send(acct("gemini-web"), "تابع", state, {})
    assert "1097" in exc.value.message
    assert contexts == ["conv-legacy"]
    assert state == {
        "conversation_id": "conv-legacy",
        "response_id": "resp-old",
        "choice_id": "choice-old",
    }


@pytest.mark.asyncio
async def test_guest_conversation_unknown_id_raises_instead_of_echoing_id():
    p = make_providers()
    with pytest.raises(ProviderError) as exc:
        await p.conversation(acct("gemini-web"), "conv-unknown")
    assert exc.value.status == 404


@pytest.mark.asyncio
async def test_gemini_web_rejects_different_conversation_id_on_continuation():
    """لا تُستبدل المحادثة الأصلية بصمت إذا أعاد Google معرّف محادثة آخر."""
    responses = []

    def stream_payload(cid, rid, choice, text):
        return (
            ")]}'\n\n"
            + json.dumps(
                [
                    [
                        "wrb.fr",
                        None,
                        json.dumps([None, [cid, rid], None, None, [[choice, [text]]]]),
                    ]
                ]
            )
            + "\n"
        )

    def capture(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("StreamGenerate"):
            index = len(responses)
            responses.append(request)
            if index == 0:
                return httpx.Response(
                    200, text=stream_payload("conv-original", "r1", "rc1", "أول")
                )
            return httpx.Response(
                200, text=stream_payload("conv-other", "r2", "rc2", "رد آخر")
            )
        return httpx.Response(200, text=GEMINI_PAGE)

    p = Providers(transport=httpx.MockTransport(capture))
    state = {}
    await p.send(acct("gemini-web"), "أول", state, {})
    with pytest.raises(ProviderError) as exc:
        await p.send(acct("gemini-web"), "تابع", state, {})
    assert "محادثة مختلفة" in exc.value.message
    assert state["conversation_id"] == "conv-original"
    assert state["response_id"] == "r1"
    assert state["choice_id"] == "rc1"


def test_gemini_web_fixed_local_conversation_id_continues_after_restart(
    tmp_path, monkeypatch
):
    """الوضع الثابت بمعرّف محادثة محلي يحلّ إلى حالة Google الأصلية ويستمر في
    المحادثة نفسها، ويحفظ الربط ليبقى بعد إعادة تشغيل البروكسي."""
    monkeypatch.setenv("ADMIN_PASSWORD", "test-admin-password-local")
    stream_requests = []

    def capture(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/":
            return httpx.Response(
                200,
                text=GEMINI_PAGE,
                headers={"Set-Cookie": "NID=bound-nid; Path=/"},
            )
        if request.url.path.endswith("StreamGenerate"):
            stream_requests.append(request)
            index = len(stream_requests)
            payload = [
                None,
                ["c_live_1", f"r{index}"],
                None,
                None,
                [[f"rc{index}", [f"رد {index}"]]],
            ]
            return httpx.Response(
                200,
                text=")]}'\n\n"
                + json.dumps([["wrb.fr", None, json.dumps(payload)]])
                + "\n",
            )
        return httpx.Response(404, text="unmocked")

    upstream = Providers(transport=httpx.MockTransport(capture))
    app = create_app(tmp_path, upstream)
    from fastapi.testclient import TestClient

    c = TestClient(app, raise_server_exceptions=False)
    assert (
        c.post(
            "/admin/api/login", json={"password": "test-admin-password-local"}
        ).status_code
        == 200
    )
    account = c.post(
        "/admin/api/accounts",
        json={"provider": "gemini-web", "credential": "", "label": "GW Fixed"},
    ).json()
    aid = account["id"]
    assert c.post(f"/admin/api/accounts/{aid}/connect").status_code == 200
    key = c.post("/admin/api/keys", json={"name": "k", "models": ["*"]}).json()["key"]
    headers = {"Authorization": "Bearer " + key}
    model = "gemini-web/gemini-3.5-flash"
    first = c.post(
        "/v1/chat/completions",
        headers=headers,
        json={"model": model, "messages": [{"role": "user", "content": "أول"}]},
    )
    assert first.status_code == 200
    assert first.json()["choices"][0]["message"]["content"] == "رد 1"
    local_id = first.json()["conversation_id"]
    assert app.state.store.conversation_summaries()[0]["remote_id"] == "c_live_1"
    assert (
        c.patch(
            f"/admin/api/accounts/{aid}",
            json={
                "settings": {
                    "conversation_mode": "fixed",
                    "conversation_id": local_id,
                    "model": "gemini-3.5-flash",
                }
            },
        ).status_code
        == 200
    )
    second = c.post(
        "/v1/chat/completions",
        headers=headers,
        json={"model": model, "messages": [{"role": "user", "content": "تابع"}]},
    )
    assert second.status_code == 200
    assert second.json()["choices"][0]["message"]["content"] == "رد 2"
    second_req = form(stream_requests[1])
    second_data = json.loads(json.loads(second_req["f.req"])[1])
    assert second_data[2][:3] == ["c_live_1", "r1", "rc1"]
    assert "NID=bound-nid" in stream_requests[1].headers.get("Cookie", "")
    stored = app.state.store.remote_state(aid, local_id)
    assert stored["conversation_id"] == "c_live_1"
    assert stored["response_id"] == "r2"
    c.close()
    app.state.store.close()

    restarted = create_app(tmp_path, Providers(transport=httpx.MockTransport(capture)))
    c2 = TestClient(restarted, raise_server_exceptions=False)
    assert (
        c2.post(
            "/admin/api/login", json={"password": "test-admin-password-local"}
        ).status_code
        == 200
    )
    third = c2.post(
        "/v1/chat/completions",
        headers=headers,
        json={"model": model, "messages": [{"role": "user", "content": "مرة أخرى"}]},
    )
    assert third.status_code == 200
    assert third.json()["choices"][0]["message"]["content"] == "رد 3"
    third_req = form(stream_requests[2])
    third_data = json.loads(json.loads(third_req["f.req"])[1])
    assert third_data[2][:3] == ["c_live_1", "r2", "rc2"]
    assert "NID=bound-nid" in stream_requests[2].headers.get("Cookie", "")
    assert restarted.state.store.remote_state(aid, local_id)["conversation_id"] == "c_live_1"
    c2.close()
    restarted.state.store.close()


@pytest.mark.asyncio
async def test_gemini_web_reports_bard_error_info_instead_of_empty():
    error_stream = (
        ")]}'\n\n"
        + json.dumps(
            [
                [
                    "wrb.fr",
                    None,
                    None,
                    None,
                    None,
                    [
                        13,
                        None,
                        [
                            [
                                "type.googleapis.com/assistant.boq.bard.application.BardErrorInfo",
                                [1097, None],
                            ]
                        ],
                    ],
                ]
            ]
        )
        + "\n"
    )
    attempts = {"n": 0}

    def failing(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("StreamGenerate"):
            attempts["n"] += 1
            return httpx.Response(200, text=error_stream)
        return httpx.Response(200, text=GEMINI_PAGE)

    p = make_providers()
    p.transport = httpx.MockTransport(failing)
    p.guest.gemini_web_sessions.clear()
    with pytest.raises(ProviderError) as exc:
        await p.send(acct("gemini-web"), "س", {}, {})
    assert "1097" in exc.value.message
    # محاولة واحدة بالجلسة الأصلية وأخرى بالجلسة المحدّثة فقط.
    assert attempts["n"] == 2


@pytest.mark.asyncio
async def test_gemini_web_upstream_503_surfaces_clear_error():
    def unavailable(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("StreamGenerate"):
            return httpx.Response(503, text="overloaded")
        return httpx.Response(200, text=GEMINI_PAGE)

    p = make_providers()
    p.transport = httpx.MockTransport(unavailable)
    p.guest.gemini_web_sessions.clear()
    with pytest.raises(ProviderError) as exc:
        await p.send(acct("gemini-web"), "س", {}, {})
    assert "HTTP 503" in exc.value.message
    assert exc.value.status == 503


@pytest.mark.asyncio
async def test_gemini_web_streams_cumulative_frames_live():
    """الإطارات التراكمية تُبث فور وصولها: عميل البث يستقبل الزيادات
    لحظيًا قبل اكتمال الطلب."""
    frame1 = json.dumps(GEMINI_PAYLOAD)
    payload_short = [
        None,
        ["conv-web-1", "resp-web-1"],
        None,
        None,
        [["choice-web-1", ["مرحبا من"]]],
    ]
    stream = (
        ")]}'\n\n"
        + json.dumps([["wrb.fr", None, json.dumps(payload_short)]])
        + "\n\n"
        + json.dumps([["wrb.fr", None, frame1]])
        + "\n"
    )
    p = make_providers()
    p.transport = httpx.MockTransport(
        lambda request: (
            httpx.Response(200, text=stream)
            if request.url.path.endswith("StreamGenerate")
            else httpx.Response(200, text=GEMINI_PAGE)
        )
    )
    p.guest.gemini_web_sessions.clear()
    from proxy.live import live_events

    chunks = []

    async def generate():
        return await p.send(acct("gemini-web"), "مرحبا", {}, {"model": "gemini-3.5-flash"})

    async for kind, value in live_events(generate):
        if kind == "text":
            chunks.append(value)
    assert "".join(chunks) == "مرحبا من Gemini Web"
    # أول زيادة وصلت قبل الاكتمال (إطار منفصل)، وليست كتلة واحدة نهائية.
    assert len(chunks) >= 2


# ---------------------------------------------------------------- DeepAI
@pytest.mark.asyncio
async def test_deepai_send_form_fields_and_history_state():
    p = make_providers()
    state = {}
    text = await p.send(
        acct("deepai"), "سؤال أول", state, {"model": "glm-5.3-flash"}
    )
    assert text == "رد DeepAI النصي"
    assert state["session_uuid"]
    await p.send(acct("deepai"), "سؤال ثانٍ", state, {"model": "glm-5.3-flash"})
    assert state["deepai_history"][0]["role"] == "user"
    assert state["deepai_history"][1]["role"] == "assistant"
    assert state["conversation_id"] == state["session_uuid"]


@pytest.mark.asyncio
async def test_deepai_request_shape_is_faithful():
    seen = {}

    def capture(request: httpx.Request) -> httpx.Response:
        seen["request"] = request
        return httpx.Response(200, text="تم")

    p = Providers(transport=httpx.MockTransport(capture))
    await p.send(
        acct("deepai", "deepai-pro-key"),
        "سؤال",
        {},
        {"model": "glm-5.3-flash", "thinking_enabled": True, "search_enabled": True},
    )
    request = seen["request"]
    assert request.headers["api-key"] == "deepai-pro-key"
    assert request.headers["user-agent"] == "Mozilla/5.0"
    data = form(request)
    assert data["model"] == "glm-5.3-flash"
    assert data["chat_style"] == "chat"
    assert data["language"] == "en"
    assert data["hacker_is_stinky"] == "very_stinky"
    assert data["tool_activity_support"] == "1"
    assert data["thinking_image_tool_support"] == "1"
    assert data["enabled_tools"] == '["image_generator","image_editor"]'
    assert data["web_access_enabled"] == "true"
    assert data["thinking_support"] == "1"
    history = json.loads(data["chatHistory"])
    assert history == [{"role": "user", "content": "سؤال"}]

    # بلا تفعيل التفكير لا تُرسل thinking_support، والضيف بلا api-key.
    await p.send(acct("deepai"), "سؤال", {}, {"model": "glm-5.3-flash"})
    data = form(seen["request"])
    assert "thinking_support" not in data
    assert data["web_access_enabled"] == "false"
    assert "api-key" not in seen["request"].headers


@pytest.mark.asyncio
async def test_deepai_paid_and_quota_errors():
    def handler(request: httpx.Request) -> httpx.Response:
        data = form(request)
        history = json.loads(data["chatHistory"])
        prompt = history[-1]["content"]
        if "مدفوع" in prompt:
            return httpx.Response(
                402, text="Only paid accounts can use genius models."
            )
        if "الحصة" in prompt:
            return httpx.Response(429, text="try it exceeded the free quota.")
        return httpx.Response(200, text="ok")

    p = Providers(transport=httpx.MockTransport(handler))
    with pytest.raises(ProviderError) as paid:
        await p.send(acct("deepai"), "مدفوع", {}, {})
    assert paid.value.status == 402
    with pytest.raises(ProviderError) as quota:
        await p.send(acct("deepai"), "الحصة", {}, {})
    assert quota.value.status == 429


@pytest.mark.asyncio
async def test_deepai_image_needs_key_and_returns_url():
    p = make_providers()
    with pytest.raises(ProviderError):
        await p.image(acct("deepai"), "قطة", "1:1")
    url = await p.image(acct("deepai", "deepai-pro-key"), "قطة", "1:1")
    assert url == "https://api.deepai.org/out/img.png"


# ---------------------------------------------------------------- GigaChat
def test_giga_derive_auth_session_id_checksum():
    device = "cc540466-dc61-403f-8836-ab4c630ad228"
    value = derive_auth_session_id(device)
    assert value.count("-") == 4
    raw = value.replace("-", "")
    r = bytearray(int(raw[i : i + 2], 16) for i in range(0, 32, 2))
    dev = bytearray(
        int(device.replace("-", "")[i : i + 2], 16) for i in range(0, 32, 2)
    )
    i = r[6] & 0x0F
    a = 7 + i
    assert a <= 15
    checksum = (sum(dev) + sum(r) - r[a]) % 256
    assert r[a] == checksum


@pytest.mark.asyncio
async def test_giga_guest_login_then_chat_and_continuation():
    p = make_providers()
    state = {}
    text = await p.send(acct("giga"), "مرحبا", state, {"model": "reasoning"})
    assert text == "أهلا بك"
    assert state["giga_session"] == "s-1"
    assert state["conversation_id"] == "s-1"


@pytest.mark.asyncio
async def test_giga_request_shape_is_faithful():
    seen = []
    state_flags = {}

    def capture(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/prelogin/login"):
            return httpx.Response(
                200,
                json={"status": "ok"},
                headers=[("set-cookie", "_sd_user_id=user-42; Path=/")],
            )
        if "/sessions/s-1/request" in request.url.path:
            state_flags["continued"] = True
            return httpx.Response(200, text=GIGA_SSE)
        return httpx.Response(200, text=GIGA_SSE)

    p = Providers(transport=httpx.MockTransport(capture))
    state = {}
    await p.send(acct("giga"), "مرحبا", state, {"model": "reasoning"})
    assert state_flags.get("continued") is None
    login, chat = seen[0], seen[1]
    # الطلب الأول تسجيل دخول الضيف، والثاني إنشاء الجلسة.
    assert chat.headers["x-device-id"] == login.headers["X-Prelogin-User-Id"]
    assert chat.headers["X-Application-Name"] == "gigachat-b2c-web-neo"
    assert chat.headers["X-Application-Version"] == "0.15.13"
    assert "_sd_user_id=user-42" in chat.headers.get("cookie", "")
    assert chat.headers["accept"] == "text/event-stream, application/json"
    body = json.loads(chat.content.decode("utf-8"))
    assert body["agent"] == GIGA_AGENTS["reasoning"]["guest"]
    assert body["featureFlags"] == ["REASONING"]
    # المتابعة تستخدم معرّف الجلسة في المسار.
    await p.send(acct("giga"), "متابعة", state, {"model": "reasoning"})
    assert state_flags.get("continued") is True


@pytest.mark.asyncio
async def test_giga_stream_error_and_empty_answer():
    p = make_providers()
    p.guest.giga_sessions["test-giga"] = {
        "device_id": "cc540466-dc61-403f-8836-ab4c630ad228",
        "cookies": {"_sd_user_id": "u"},
        "sd_user_id": "u",
        "authed": False,
        "sm_sess": "",
    }

    def failing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            text='data: {"sessionId": "s-9", "status": "ERROR", "error": "boom"}\n\n',
        )

    p.transport = httpx.MockTransport(failing)
    with pytest.raises(ProviderError):
        await p.send(acct("giga"), "س", {}, {})

    def empty(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text='data: {"sessionId": "s-9"}\n\n')

    p.transport = httpx.MockTransport(empty)
    with pytest.raises(ProviderError):
        await p.send(acct("giga"), "س", {}, {})


@pytest.mark.asyncio
async def test_giga_authed_uses_sm_sess_and_back_web_base():
    seen = {}

    def capture(request: httpx.Request) -> httpx.Response:
        seen["request"] = request
        return httpx.Response(200, text=GIGA_SSE)

    p = Providers(transport=httpx.MockTransport(capture))
    state = {}
    await p.send(
        acct("giga", "_sm_sess-value-123"), "مرحبا", state, {"model": "giga"}
    )
    request = seen["request"]
    assert request.url.path.startswith("/api/giga-back-web/")
    assert "_sm_sess=_sm_sess-value-123" in request.headers.get("cookie", "")
    assert "x-device-id" not in request.headers
    body = json.loads(request.content.decode("utf-8"))
    assert body["agent"] == GIGA_AGENTS["giga"]["authed"]


# ------------------------------------------------- الربط الكامل عبر التطبيق
def test_guest_account_registers_connects_and_completes(tmp_path, monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD", "test-admin-password-local")
    upstream = make_providers()
    app = create_app(tmp_path, upstream)
    from fastapi.testclient import TestClient

    c = TestClient(app, raise_server_exceptions=False)
    assert (
        c.post(
            "/admin/api/login", json={"password": "test-admin-password-local"}
        ).status_code
        == 200
    )
    created = c.post(
        "/admin/api/accounts", json={"provider": "gemini-web", "credential": ""}
    )
    assert created.status_code == 200
    account = created.json()
    assert account["label"] == "Gemini Web"
    assert account["provider"] == "gemini-web"
    assert (
        c.post("/admin/api/accounts/" + account["id"] + "/connect").status_code == 200
    )
    key = c.post("/admin/api/keys", json={"name": "k", "models": ["*"]}).json()["key"]
    headers = {"Authorization": "Bearer " + key}
    models = c.get("/v1/models", headers=headers).json()
    ids = [m["id"] for m in models["data"]]
    assert "gemini-web/gemini-3.5-flash" in ids
    completion = c.post(
        "/v1/chat/completions",
        headers=headers,
        json={
            "model": "gemini-web/gemini-3.5-flash",
            "messages": [{"role": "user", "content": "مرحبا"}],
        },
    )
    assert completion.status_code == 200
    assert (
        completion.json()["choices"][0]["message"]["content"]
        == "مرحبا من Gemini Web"
    )
    c.close()
    app.state.store.close()


# ------------------------------------------- موت الجلسة مع حالة قديمة (1097)
def test_gemini_web_dead_session_rebuilds_from_client_history(tmp_path, monkeypatch):
    """حالة قديمة أُنشئت قبل حفظ ربط الجلسة وسجل الحوار (كما في الإصدار
    12.1.0) وبعد إعادة تشغيل الخادم: Google يرفض الاستمرار بجلسة أخرى برمز
    1097. يجب أن يستمد المحرك سياق إعادة البناء من تاريخ رسائل العميل
    ويُعاد بناء المحادثة في محادثة جديدة بدل رسالة «ابدأ محادثة جديدة»."""
    from fastapi.testclient import TestClient

    monkeypatch.setenv("ADMIN_PASSWORD", "test-admin-password-local")
    seen = []
    creations = {"n": 0}

    def reject_continuations(request: httpx.Request) -> httpx.Response:
        url = request.url
        if url.host == "gemini.google.com" and url.path == "/":
            return httpx.Response(200, text=GEMINI_PAGE)
        if url.host == "gemini.google.com" and url.path.endswith("StreamGenerate"):
            freq = json.loads(form(request)["f.req"])
            data = json.loads(freq[1])
            context = data[2] or []
            prompt = data[0][0]
            if context and context[0]:
                # جلسة الإنشاء ماتت: أي استمرار يُرفض برمز 1097.
                seen.append({"context": context[0], "prompt": prompt})
                line = json.dumps(
                    [["er", "diag", "BardErrorInfo", [1097, "session expired"]]]
                )
                return httpx.Response(200, text=")]}'\n\n" + line + "\n")
            # محادثة جديدة (أول رسالة أو إعادة بناء): تنجح بمعرّف جديد.
            creations["n"] += 1
            cid = "conv-web-" + str(creations["n"])
            seen.append({"context": "", "prompt": prompt})
            payload = [
                None,
                [cid, "resp-" + cid],
                None,
                None,
                [["choice-" + cid, ["رد بعد إعادة البناء وسياق كامل"]]],
            ]
            stream = (
                ")]}'\n\n"
                + json.dumps([["wrb.fr", None, json.dumps(payload)]])
                + "\n"
            )
            return httpx.Response(200, text=stream)
        return httpx.Response(404, text="unmocked " + str(url))

    app = create_app(tmp_path, Providers(transport=httpx.MockTransport(reject_continuations)))
    c = TestClient(app, raise_server_exceptions=False)
    assert (
        c.post(
            "/admin/api/login", json={"password": "test-admin-password-local"}
        ).status_code
        == 200
    )
    account = c.post(
        "/admin/api/accounts", json={"provider": "gemini-web", "credential": ""}
    ).json()
    assert c.post("/admin/api/accounts/" + account["id"] + "/connect").status_code == 200
    key = c.post("/admin/api/keys", json={"name": "k", "models": ["*"]}).json()["key"]
    headers = {**{"Authorization": "Bearer " + key}, "X-Conversation-ID": "test-chat-1"}
    first = "احفظ هذا الرقم السري: 4197. أكّد الحفظ بكلمة واحدة."
    r1 = c.post(
        "/v1/chat/completions",
        headers=headers,
        json={"model": "gemini-web/gemini-3.5-flash", "messages": [{"role": "user", "content": first}]},
    )
    assert r1.status_code == 200, r1.text[:400]
    cid = "test-chat-1"
    answer1 = r1.json()["choices"][0]["message"]["content"]
    assert creations["n"] == 1

    # محاكاة حالة الإصدار القديم: حذف ربط الجلسة وسجل الحوار من الحالة المحفوظة.
    store = app.state.store
    state = store.local_conversation_state(account["id"], cid)
    assert state and state.get("conversation_id")
    state.pop("_gemini_session", None)
    state.pop("gemini_web_transcript", None)
    store.run(
        "UPDATE conversations SET state=? WHERE id=?",
        (store.seal(state), cid),
    )
    store.save_remote_state(account["id"], state)

    # متابعة بعد إعادة التشغيل بتاريخ كامل من العميل — كانت تفشل بـ1097.
    r2 = c.post(
        "/v1/chat/completions",
        headers=headers,
        json={
            "model": "gemini-web/gemini-3.5-flash",
            "messages": [
                {"role": "user", "content": first},
                {"role": "assistant", "content": answer1},
                {"role": "user", "content": "ما هو الرقم السري؟ أجب بالرقم فقط."},
            ],
        },
    )
    assert r2.status_code == 200, r2.text[:400]
    assert r2.json()["choices"][0]["message"]["content"] == "رد بعد إعادة البناء وسياق كامل"

    # محاولتا استمرار رُفضتا بـ1097، ثم نجحت إعادة البناء في محادثة جديدة.
    continuations = [r for r in seen if r["context"]]
    assert len(continuations) == 2
    assert continuations[0]["context"] == state["conversation_id"]
    rebuild = seen[-1]
    assert rebuild["context"] == ""
    # سياق العميل بُذر في إعادة البناء: الرقم السري ورد المساعد السابق موجودان.
    assert "4197" in rebuild["prompt"]
    assert answer1 in rebuild["prompt"]

    # المحادثة المحفوظة تحولت للمحادثة الجديدة وتحمل سجل حوار محدثًا.
    saved = store.local_conversation_state(account["id"], cid)
    assert saved["conversation_id"] == "conv-web-2"
    assert saved["rebuilt_from"] == state["conversation_id"]
    assert saved["gemini_web_transcript"][-2]["role"] == "user"
    assert saved["gemini_web_transcript"][-2]["content"].endswith("أجب بالرقم فقط.")
    assert saved["gemini_web_transcript"][-1]["role"] == "assistant"
    c.close()
    app.state.store.close()
