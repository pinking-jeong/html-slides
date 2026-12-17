"""편집기의 ‘요청’ 탭(수정 요청 — 고칠 내용을 글로 적어 보내면 클로디가 고친다)과 받는 쪽 slides requests.
편집기는 브라우저(Playwright)로 눌러 보고 GitHub 의 contents API 는 가로채 본다. 받는 쪽은 이 PC 의 git 저장소로 본다."""
import http.client
import json
import re
from pathlib import Path

import pytest

import build_manifest as bm
import slides
from test_editor import (BUILDER, NOREPLY, QUIET, TOKEN, DeckHub, blob_sha, browser, decks, frame,  # noqa: F401 — fixture
                         local_edit, make_site, open_editor, serve, state)
from test_slides import env, git, remote_files, remote_show, run, subjects, web_upload  # noqa: F401 — env 는 fixture

pw = pytest.importorskip("playwright.sync_api")

REQ = "decks/_requests/builder.json"
DECK = "decks/builder.html"
ID_RE = re.compile(r"^q-[0-9a-z]+-[0-9a-z]{6}$")


def item(rid: str, text: str, **kw) -> dict:
    base = {"id": rid, "at": "2026-12-01T01:02:03.000Z", "scope": "slide", "n": 2, "key": "s02", "title": "둘째",
            "pick": "", "base": "", "text": text, "status": "open", "reply": None}
    return {**base, **kw}


def packed(items: list, deck: str = DECK) -> bytes:
    return slides.pack_requests(slides.tidy_requests({"v": 1, "deck": deck, "items": items}, deck))


def stored(hub: DeckHub, rel: str = REQ) -> dict:
    return json.loads(hub.files[rel].decode("utf-8"))


def req_puts(hub: DeckHub) -> list[dict]:
    return [c for c in hub.puts() if c["path"].startswith("decks/_requests/")]


def open_tab(page) -> None:
    page.click("#tabReq")
    pw.expect(page.locator("#panReq")).to_be_visible()
    pw.expect(page.locator("#reqSend")).to_be_enabled()          # 처음 읽기가 끝났다


def send(page, text: str, token: bool = True) -> None:
    page.fill("#reqText", text)
    page.click("#reqSend")
    if token and page.locator("#tokenDlg").is_visible():
        page.fill("#token", TOKEN)
        page.click("#tokenGo")


def settled(page, hub: DeckHub, n: int) -> None:
    """요청 파일을 n 번 쓰고 보내기 단추가 다시 켜질 때까지."""
    for _ in range(100):
        if len(req_puts(hub)) >= n and page.locator("#reqSend").is_enabled():
            return
        page.wait_for_timeout(100)
    raise AssertionError("요청을 쓰는 일이 끝나지 않았습니다")


def rows(page) -> list[dict]:
    return page.evaluate("""() => [...document.querySelectorAll('#reqList li.req')].map((li) => ({
        id: li.dataset.id, status: li.dataset.status, state: li.querySelector('.req-st').textContent,
        where: li.querySelector('.req-h').firstElementChild.textContent, text: li.querySelector('.req-x').textContent,
        reply: li.querySelector('.req-re') ? li.querySelector('.req-re').textContent : null,
        pick: li.querySelector('.req-pk') ? li.querySelector('.req-pk').textContent : null,
        acts: [...li.querySelectorAll('.req-acts button')].map((b) => b.textContent) }))""")


# ---------- 편집기: 보내기

def test_request_for_the_current_slide_is_committed_and_listed(browser, decks):
    base, hub = decks
    deck_sha = blob_sha(hub.files[DECK])
    ctx, page, errors = open_editor(browser, base, "builder", hub)
    # 열 때 기다리는 요청 수를 읽는다 — 토큰 없이(공개 저장소), 파일이 없으면 없는 대로
    first = next(c for c in hub.calls if c["path"] == REQ)
    assert first["method"] == "GET" and first["auth"] is None
    assert page.locator("#reqCount").is_hidden() and page.locator("#reqOpenN").is_hidden()

    page.click("#reqOpen")                                        # 위 막대의 ‘수정 요청’ → 요청 탭, 글 칸에 초점
    pw.expect(page.locator("#panReq")).to_be_visible()
    assert page.get_attribute("#tabReq", "aria-selected") == "true" and page.locator("#panToc").is_hidden()
    assert page.evaluate("document.activeElement.id") == "reqText"
    assert page.inner_text("#reqWhere") == "1장 · 표지" and page.locator("#reqPrev").is_disabled()
    assert "공개 저장소" in page.inner_text("#reqNote")
    page.click("#reqNext")                                        # 탭 안에서 장을 넘긴다
    assert page.inner_text("#reqWhere") == "2장 · 둘째" and state(page)["cur"] == 1

    page.fill("#reqText", "제목을 더 짧게 줄여줘")
    page.click("#reqSend")
    pw.expect(page.locator("#tokenDlg")).to_be_visible()          # 토큰 창은 요청 보내기에 맞는 글로
    assert page.inner_text("#tokenTitle") == "GitHub 토큰으로 요청 보내기" and page.inner_text("#tokenGo") == "보내기"
    page.fill("#token", TOKEN)
    page.click("#tokenGo")
    settled(page, hub, 1)

    put = req_puts(hub)[0]
    body = json.loads(put["body"])
    assert put["path"] == REQ and put["auth"] == f"Bearer {TOKEN}"
    assert body["message"] == "docs: 수정 요청 — 2장 · builder.html(웹 편집기)" and "[skip ci]" not in body["message"]
    assert body["author"] == NOREPLY and body["committer"] == NOREPLY and body["branch"] == "main" and "sha" not in body
    data = stored(hub)
    assert data["v"] == 1 and data["deck"] == DECK and len(data["items"]) == 1
    it = data["items"][0]
    assert ID_RE.match(it["id"]) and re.match(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$", it["at"])
    assert {k: it[k] for k in ("scope", "n", "key", "title", "pick", "text", "status", "reply")} == {
        "scope": "slide", "n": 2, "key": "s02", "title": "둘째", "pick": "", "text": "제목을 더 짧게 줄여줘",
        "status": "open", "reply": None}
    assert it["base"] == deck_sha                                 # 어느 판을 보고 적은 요청인지
    assert hub.files[REQ] == packed(data["items"])                # 받는 쪽(slides)이 쓰는 바이트와 같은 줄 모양

    assert page.input_value("#reqText") == "" and "요청을 보냈습니다" in page.inner_text("#status")
    got = rows(page)
    assert [(r["where"], r["text"], r["state"], r["acts"]) for r in got] == [
        ("2", "제목을 더 짧게 줄여줘", "기다리는 중", ["고치기", "지우기"])]
    assert page.inner_text("#reqCount") == "1" and page.inner_text("#reqOpenN") == "1"
    assert page.inner_text("#reqShowSlide") == "이 장 1" and page.inner_text("#reqShowAll") == "전체 1"

    page.click("#reqNext")                                        # 다른 장에서는 그 장의 요청만
    assert rows(page) == [] and "이 장에 보낸 요청은 없습니다" in page.inner_text("#reqState")
    send(page, "표를 두 줄로 늘려줘")                              # 토큰은 다시 묻지 않고, 읽은 판 위에 쓴다
    settled(page, hub, 2)
    assert not page.locator("#tokenDlg").is_visible()
    assert json.loads(req_puts(hub)[1]["body"])["sha"] == blob_sha(packed(data["items"]))
    assert [(x["n"], x["key"], x["title"]) for x in stored(hub)["items"]] == [(2, "s02", "둘째"), (3, "s03", "셋째")]
    assert page.inner_text("#reqCount") == "2"

    page.click("#tabToc")                                         # 차례에는 기다리는 요청이 있는 장에 표시
    assert page.evaluate("[...document.querySelectorAll('#toc li')].map((li) => li.hasAttribute('data-req'))") == [
        False, True, True]
    assert state(page)["dirty"] is False and state(page)["undo"] == 0      # 요청은 덱을 고치지 않는다
    assert [c["path"] for c in hub.puts()] == [REQ, REQ]
    ctx.close()
    assert errors == []


def test_deck_wide_request_picked_box_and_filters(browser, decks):
    base, hub = decks
    ctx, page, errors = open_editor(browser, base, "builder", hub)
    page.keyboard.press("PageDown")
    frame(page).locator("section.slide").nth(1).locator("[data-name=title] .tin p").click()    # 상자를 고른 채
    open_tab(page)
    pw.expect(page.locator("#reqPickRow")).to_be_visible()
    assert "둘째 장 제목" in page.inner_text("#reqPickText")
    send(page, "이 상자의 글을 파랗게")
    settled(page, hub, 1)
    assert stored(hub)["items"][0]["pick"] == "둘째 장 제목"
    assert rows(page)[0]["pick"] == "고른 상자 — “둘째 장 제목”"

    page.check("#reqScopeDeck")                                   # 덱 전체 — 장·고른 상자를 붙이지 않는다
    assert page.inner_text("#reqWhere") == "덱 전체 — 3장 모두" and page.locator("#reqPickRow").is_hidden()
    send(page, "모든 장의 ‘본론’을 ‘본문’으로")
    settled(page, hub, 2)
    whole = stored(hub)["items"][1]
    assert {k: whole[k] for k in ("scope", "n", "key", "title", "pick")} == {
        "scope": "deck", "n": 0, "key": "", "title": "", "pick": ""}
    assert json.loads(req_puts(hub)[1]["body"])["message"] == "docs: 수정 요청 — 덱 전체 · builder.html(웹 편집기)"
    assert [r["where"] for r in rows(page)] == ["2"]              # ‘이 장’에는 이 장의 요청만
    page.click("#reqShowAll")
    assert [r["where"] for r in rows(page)] == ["덱 전체", "2"]    # 새것부터
    assert page.inner_text("#reqShowSlide") == "이 장 1" and page.inner_text("#reqShowAll") == "전체 2"
    page.locator("#reqList .ix-go").click()                       # 장 번호를 누르면 그 장으로
    assert state(page)["cur"] == 1
    ctx.close()
    assert errors == []


# ---------- 편집기: 답 보기·고치기·지우기

def test_answers_show_and_requests_can_be_edited_deleted_and_cleared(browser, decks):
    base, hub = decks
    hub.files[REQ] = packed([
        item("q-done01", "제목을 줄여줘", n=1, key="s01", title="표지", status="done",
             reply={"at": "2999-01-01T00:00:00+09:00", "note": "제목을 ‘시험 덱’으로 줄였습니다.", "commit": "abc1234"}),
        item("q-hold01", "그림을 바꿔줘", status="hold",
             reply={"at": "2026-12-02T00:00:00+09:00", "note": "어느 그림으로 바꿀까요?", "commit": ""}),
        item("q-open01", "표를 넓혀줘", n=3, key="s03", title="셋째"),
    ])
    ctx, page, errors = open_editor(browser, base, "builder", hub)
    pw.expect(page.locator("#reqCount")).to_have_text("2")         # 열자마자 — 고친 것은 세지 않는다
    assert page.inner_text("#reqOpenN") == "2"
    open_tab(page)
    page.click("#reqShowAll")
    got = {r["id"]: r for r in rows(page)}
    assert [r["id"] for r in rows(page)] == ["q-open01", "q-hold01", "q-done01"]
    assert got["q-done01"]["state"] == "고쳤습니다" and got["q-done01"]["acts"] == ["지우기"]
    assert got["q-done01"]["reply"].startswith("클로디 제목을 ‘시험 덱’으로 줄였습니다.")
    assert got["q-hold01"]["state"] == "확인 필요" and "어느 그림으로 바꿀까요?" in got["q-hold01"]["reply"]
    # 편집기를 연 뒤에 고친 요청이 있다 — 열린 덱은 옛 판
    assert page.locator("#reqStale").is_visible() and "다시 열어야" in page.inner_text("#reqStale")

    page.fill("#reqText", "쓰던 새 요청")
    page.click("#reqList li[data-id=q-hold01] [data-edit]")       # 되물은 요청을 고쳐 다시 보낸다
    assert page.input_value("#reqText") == "그림을 바꿔줘" and page.inner_text("#reqSend") == "고쳐 보내기"
    assert page.locator("#reqScopeDeck").is_disabled() and page.locator("#reqCancel").is_visible()
    assert "고치는 중" in page.inner_text("#reqWhere")
    page.click("#reqCancel")                                      # 그만두면 쓰던 글을 돌려놓는다
    assert page.input_value("#reqText") == "쓰던 새 요청" and page.inner_text("#reqSend") == "보내기"
    page.fill("#reqText", "")
    # 고치던 요청이 그사이 다른 곳에서 지워졌으면 고치기를 풀고, 칸의 글은 새 요청으로 남긴다
    page.click("#reqList li[data-id=q-open01] [data-edit]")
    page.fill("#reqText", "표를 더 넓혀줘")
    before = hub.files[REQ]
    hub.files[REQ] = packed([x for x in json.loads(before)["items"] if x["id"] != "q-open01"])
    page.click("#reqRefresh")
    pw.expect(page.locator("#status")).to_contain_text("고치던 요청이 그사이")
    assert page.locator("#reqCancel").is_hidden() and page.inner_text("#reqSend") == "보내기"
    assert page.input_value("#reqText") == "표를 더 넓혀줘" and not page.locator("#reqScopeDeck").is_disabled()
    assert [r["id"] for r in rows(page)] == ["q-hold01", "q-done01"]
    hub.files[REQ] = before
    page.fill("#reqText", "")
    page.click("#reqRefresh")
    pw.expect(page.locator("#reqList li.req")).to_have_count(3)
    page.click("#reqList li[data-id=q-hold01] [data-edit]")
    send(page, "그림을 둘째 장의 화살표 그림으로 바꿔줘")
    settled(page, hub, 1)
    assert json.loads(req_puts(hub)[0]["body"])["message"] == "docs: 수정 요청 고침 — builder.html(웹 편집기)"
    held = next(x for x in stored(hub)["items"] if x["id"] == "q-hold01")
    assert held["text"] == "그림을 둘째 장의 화살표 그림으로 바꿔줘" and held["status"] == "open"
    assert held["reply"]["note"] == "어느 그림으로 바꿀까요?"       # 답은 남는다
    assert page.inner_text("#reqSend") == "보내기" and page.input_value("#reqText") == ""

    dele = page.locator("#reqList li[data-id=q-open01] [data-del]")
    dele.click()                                                  # 한 번 더 눌러야 지운다
    assert len(req_puts(hub)) == 1
    pw.expect(page.locator("#reqList li[data-id=q-open01] [data-del]")).to_have_text("정말 지우기")
    page.click("#reqList li[data-id=q-open01] [data-del]")
    settled(page, hub, 2)
    assert [x["id"] for x in stored(hub)["items"]] == ["q-done01", "q-hold01"]
    assert json.loads(req_puts(hub)[1]["body"])["message"] == "docs: 수정 요청 지움 — builder.html(웹 편집기)"

    page.click("#reqClear")                                       # 끝난 것만 치운다
    settled(page, hub, 3)
    assert [x["id"] for x in stored(hub)["items"]] == ["q-hold01"]
    assert page.locator("#reqClear").is_hidden() and page.locator("#reqStale").is_hidden()
    assert page.inner_text("#reqCount") == "1"
    ctx.close()
    assert errors == []


# ---------- 편집기: 토큰·부딪침·깨진 파일

def test_without_a_token_nothing_is_written_and_the_request_can_be_copied(browser, decks):
    base, hub = decks
    ctx, page, errors = open_editor(browser, base, "builder", hub)
    ctx.grant_permissions(["clipboard-read", "clipboard-write"])
    open_tab(page)
    send(page, "표지 제목을 굵게", token=False)
    pw.expect(page.locator("#tokenDlg")).to_be_visible()
    page.click("#tokenCancel")
    pw.expect(page.locator("#status")).to_contain_text("글로 복사")
    assert req_puts(hub) == [] and page.input_value("#reqText") == "표지 제목을 굵게"     # 쓴 글은 그대로
    page.click("#reqCopy")
    pw.expect(page.locator("#status")).to_contain_text("복사했습니다")
    assert page.evaluate("navigator.clipboard.readText()").splitlines() == [      # Windows 클립보드는 줄 끝을 CRLF 로 바꾼다
        "[html-slides 수정 요청]", "덱: 빌더 시험 덱 (decks/builder.html)", "범위: 1장 · 표지 (key s01)",
        "요청: 표지 제목을 굵게"]

    hub.put_status = 401                                          # 틀린 토큰 — 까닭을 보이며 다시 묻고, 버린다
    page.click("#reqSend")
    page.fill("#token", "github_pat_wrong")
    page.click("#tokenGo")
    pw.expect(page.locator("#tokenErr")).to_contain_text("토큰이 맞지 않거나")
    hub.put_status = None
    page.fill("#token", TOKEN)
    page.click("#tokenGo")
    settled(page, hub, 2)
    assert [x["text"] for x in stored(hub)["items"]] == ["표지 제목을 굵게"]
    assert [c["auth"] for c in req_puts(hub)] == ["Bearer github_pat_wrong", f"Bearer {TOKEN}"]
    ctx.close()
    assert errors == []


class RacingHub(DeckHub):
    """요청 파일을 처음 쓰려는 순간, 다른 곳(클로디·다른 창)이 먼저 그 파일을 바꾼다."""

    def __init__(self, files, meanwhile: bytes):
        super().__init__(files)
        self.meanwhile = meanwhile

    def __call__(self, route, request):
        if request.method == "PUT" and request.url.endswith("/_requests/builder.json") and self.meanwhile:
            self.files[REQ], self.meanwhile = self.meanwhile, b""
        return super().__call__(route, request)


def test_a_change_made_elsewhere_is_kept_when_sending(browser, tmp_path, serve):
    site, root = make_site(tmp_path, {"builder.html": BUILDER})
    first = item("q-first1", "먼저 보낸 요청")
    answered = {**first, "status": "done", "reply": {"at": "2026-12-03T00:00:00+09:00", "note": "고쳤습니다.", "commit": ""}}
    hub = RacingHub({DECK: (root / "decks/builder.html").read_bytes(), REQ: packed([first])}, packed([answered]))
    ctx, page, errors = open_editor(browser, serve(site), "builder", hub)
    open_tab(page)
    send(page, "나중에 보낸 요청")
    settled(page, hub, 2)                                         # 첫 쓰기는 409, 다시 읽어 그 위에 쓴다
    got = stored(hub)["items"]
    assert [(x["id"], x["status"]) for x in got[:1]] == [("q-first1", "done")] and got[0]["reply"]["note"] == "고쳤습니다."
    assert got[1]["text"] == "나중에 보낸 요청" and len(got) == 2
    assert "요청을 보냈습니다" in page.inner_text("#status")
    ctx.close()
    assert errors == []


def test_a_broken_request_file_is_left_alone(browser, decks):
    base, hub = decks
    hub.files[REQ] = b"{ not json"
    ctx, page, errors = open_editor(browser, base, "builder", hub)
    page.click("#tabReq")
    pw.expect(page.locator("#reqState")).to_contain_text("JSON 이 아닙니다")
    send(page, "아무 요청")
    pw.expect(page.locator("#status")).to_contain_text("JSON 이 아닙니다")
    assert req_puts(hub) == [] and hub.files[REQ] == b"{ not json"      # 읽지 못한 파일을 덮어쓰지 않는다
    assert page.input_value("#reqText") == "아무 요청"
    ctx.close()
    assert errors == []


def test_request_text_is_shown_as_text_and_keys_stay_in_the_box(browser, decks):
    base, hub = decks
    bad = '<img src=x onerror="document.title=1"><b>굵게</b>'
    hub.files[REQ] = packed([item("q-html01", bad, pick=bad, status="hold",
                                  reply={"at": "2026-12-02T00:00:00Z", "note": "<script>alert(1)</script>", "commit": ""})])
    ctx, page, errors = open_editor(browser, base, "builder", hub)
    page.keyboard.press("PageDown")
    frame(page).locator("svg.el").click()                         # 상자를 고른 채
    open_tab(page)
    row = rows(page)[0]
    assert row["text"] == bad and "<script>alert(1)</script>" in row["reply"] and bad in row["pick"]
    assert page.locator("#reqList img, #reqList script, #reqList b:not(.req-re b)").count() == 0
    assert "덱 편집" in page.title()

    box = page.locator("#reqText")
    box.click()
    page.keyboard.type("abc")
    for key in ("Control+a", "Delete", "Control+z", "Control+b", "Control+d", "PageDown", "ArrowRight", "Escape"):
        page.keyboard.press(key)                                  # 글 칸의 키는 덱에 가지 않는다
    s = state(page)
    assert (s["cur"], s["n"], s["dirty"], s["undo"]) == (1, 3, False, 0)
    assert frame(page).locator("svg.el").count() == 1 and s["box"]["x"] == 64
    page.fill("#reqText", "Enter 로는 보내지 않는다")
    page.focus("#reqScopeSlide")
    page.keyboard.press("Enter")                                  # 범위 단추에서 누른 Enter 는 보내기가 아니다
    page.wait_for_timeout(300)
    assert req_puts(hub) == [] and not page.locator("#tokenDlg").is_visible()
    page.fill("#reqText", "Ctrl+Enter 로 보낸다")
    page.focus("#reqText")
    page.keyboard.press("Control+Enter")
    page.fill("#token", TOKEN)
    page.click("#tokenGo")
    settled(page, hub, 1)
    assert stored(hub)["items"][-1]["text"] == "Ctrl+Enter 로 보낸다"
    page.click("#tabNum")                                         # 탭 줄의 ←→ 는 옆 탭으로 — 요청 탭도
    page.keyboard.press("ArrowRight")
    assert page.locator("#panReq").is_visible() and page.evaluate("document.activeElement.id") == "tabReq"
    ctx.close()
    assert errors == []


# ---------- 두 쪽(편집기·slides)이 같은 꼴로 읽고 쓴다

RAW = {"v": 7, "deck": "elsewhere", "extra": 1, "items": [
    item("q-good01", "  앞뒤 빈칸  ", pick="가" * 300, title="제" * 300, key="k" * 300, base="a" * 40),
    item("q-good01", "같은 id 는 앞의 것만"),
    item("bad id!", "id 가 이상함"), item("q-empty1", "   "), "글", None, {"id": "q-nokey1"},
    item("q-deck01", "덱 전체", scope="deck", n=5, key="s05", title="다섯째", pick="상자"),
    item("q-zero01", "장 번호가 없으면 덱 전체로", n=0), item("q-float1", "소수 장 번호", n=2.5),
    item("q-whole1", "정수인 소수", n=3.0), item("q-big001", "x" * 2500, status="nope", base="XYZ"),
    item("q-reply1", "답", status="done", reply={"at": "2026-12-02T00:00:00+09:00", "note": "  고침  ", "commit": "ABC"}),
    item("q-reply2", "빈 답", reply={"at": "", "note": " ", "commit": "abc1234"}),
    item("q-reply3", "답이 글", reply="고침"), item("q-uni0001", "이모지 🙂 와 \u2028 줄", title="ㄱ\tㄴ"),
    item("q-stat001", "상태가 목록", status=["done"]), item("q-stat002", "상태가 사전", status={"done": 1}),
    {**item("q-numid01", "id 가 숫자"), "id": 1234567}, {**item("q-arrid01", "id 가 목록"), "id": ["q-arrid01"]},
]}


def test_editor_and_slides_tidy_and_pack_requests_alike(browser, decks):
    base, hub = decks
    ctx, page, errors = open_editor(browser, base, "builder", hub)
    theirs = page.evaluate("""async (raw) => {
        const m = await import('./js/requests.js');
        return [JSON.stringify(m.tidy(raw, 'decks/builder.html'), null, 1) + '\\n', m.requestPath('decks/a/b c.HTML'),
                m.requestPath('decks/x.htm'), m.requestPath('other/x.html'), m.requestPath('decks/../x.html')];
    }""", RAW)
    mine = slides.tidy_requests(RAW, DECK)
    assert theirs[0] == slides.pack_requests(mine).decode("utf-8")
    assert theirs[1:] == ["decks/_requests/a/b c.json", "decks/_requests/x.json", "", ""]
    ids = [x["id"] for x in mine["items"]]
    assert ids == ["q-good01", "q-deck01", "q-zero01", "q-float1", "q-whole1", "q-big001", "q-reply1", "q-reply2",
                   "q-reply3", "q-uni0001", "q-stat001", "q-stat002"]
    by = {x["id"]: x for x in mine["items"]}
    assert by["q-good01"]["text"] == "앞뒤 빈칸" and len(by["q-good01"]["pick"]) == 120 and len(by["q-good01"]["key"]) == 200
    assert by["q-deck01"]["n"] == 0 and by["q-deck01"]["key"] == "" and by["q-zero01"]["scope"] == "deck"
    assert by["q-float1"]["scope"] == "deck" and by["q-whole1"]["n"] == 3
    assert len(by["q-big001"]["text"]) == 2000 and by["q-big001"]["status"] == "open" and by["q-big001"]["base"] == ""
    assert by["q-reply1"]["reply"] == {"at": "2026-12-02T00:00:00+09:00", "note": "고침", "commit": ""}
    assert by["q-reply2"]["reply"] is None and by["q-reply3"]["reply"] is None
    assert by["q-stat001"]["status"] == "open" and by["q-stat002"]["status"] == "open"     # 글이 아닌 상태는 기다리는 중으로
    assert slides.tidy_requests({"items": [item("q-lone001", "짝 없는 \ud800 글")]}, DECK)["items"][0]["text"] == "짝 없는 \ufffd 글"
    ctx.close()
    assert errors == []


def test_request_files_are_not_published_or_listed(tmp_path):
    site, root = make_site(tmp_path, {"builder.html": BUILDER})
    (root / "decks/_requests/conf").mkdir(parents=True)
    (root / "decks/_requests/builder.json").write_bytes(packed([item("q-secret1", "공개 사이트에는 싣지 않는다")]))
    (root / "decks/_requests/conf/talk.json").write_bytes(packed([item("q-secret2", "폴더 안도")]))
    manifest = bm.build_manifest(root, thumbs=False, cache=None, use_git=False)
    out = tmp_path / "site2"
    bm.build_site(root, out, manifest, None)
    assert [d["path"] for d in manifest["decks"]] == [DECK]
    assert not (out / "decks/_requests").exists() and (out / "decks/builder.html").is_file()
    assert "q-secret1" not in (out / "decks.json").read_text(encoding="utf-8")


# ---------- 이 PC(slides edit): 요청은 이 PC 에 남고 slides 가 답한다

def test_local_edit_requests_stay_on_this_pc_and_slides_answers_them(browser, local_edit, env, capsys):
    e = local_edit
    backups = e.session.backups.parent
    file = e.session.backups / "requests.json"
    ctx = browser.new_context(viewport={"width": 1440, "height": 900})
    page = ctx.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda x: errors.append(str(x)))
    page.on("console", lambda m: errors.append(m.text)
            if m.type == "error" and not any(q in m.text for q in QUIET) else None)
    page.goto(e.url)
    page.wait_for_selector("#app.ready", timeout=60000)
    page.click("#tabReq")
    pw.expect(page.locator("#reqSend")).to_be_enabled()
    assert "이 PC 에만" in page.inner_text("#reqNote") and not file.exists()
    page.fill("#reqText", "표지 제목을 ‘새 제목’으로")
    page.click("#reqSend")                                        # 토큰을 묻지 않는다
    pw.expect(page.locator("#reqList li.req")).to_have_count(1)
    assert not page.locator("#tokenDlg").is_visible()
    data = json.loads(file.read_text(encoding="utf-8"))
    assert data["deck"] == str(e.deck.resolve()) and data["items"][0]["text"] == "표지 제목을 ‘새 제목’으로"
    assert file.read_bytes() == slides.pack_requests(slides.tidy_requests(data, data["deck"]))
    assert re.fullmatch(r"[0-9a-f]{64}", data["items"][0]["base"])
    rid = data["items"][0]["id"]

    # 받는 쪽 — 목록에 보이고, 답을 남기면 편집기의 ‘새로 고침’에 보인다
    assert run(env, "requests", "--backup-dir", str(backups)) == 0
    out = capsys.readouterr().out
    assert f"[{rid}] 1장 · 표지 (key s01)" in out and "요청: 표지 제목을 ‘새 제목’으로" in out and "slides edit" in out
    assert run(env, "requests", "done", rid[:9], "--note", "표지 제목을 바꿨습니다.", "--backup-dir", str(backups)) == 0
    assert "고쳤습니다: 표지 제목을 바꿨습니다." in capsys.readouterr().out
    page.click("#reqRefresh")
    pw.expect(page.locator("#reqList .req-re")).to_contain_text("클로디 표지 제목을 바꿨습니다.")
    assert rows(page)[0]["state"] == "고쳤습니다" and page.locator("#reqStale").is_visible()
    assert page.locator("#reqCount").is_hidden()

    # 열쇠가 틀리거나 다른 출처에서 온 쓰기는 받지 않는다
    for headers in ({"X-HSE-Key": "x" * 43}, {"X-HSE-Key": e.session.key, "Origin": "http://evil.example"}):
        con = http.client.HTTPConnection("127.0.0.1", e.edit, timeout=10)
        con.request("PUT", "/api/requests", body=b'{"items": []}',
                    headers={"Content-Type": "application/json", "If-Match": "", **headers})
        assert con.getresponse().status == 403
        con.close()
    assert json.loads(file.read_text(encoding="utf-8"))["items"][0]["status"] == "done"
    ctx.close()
    assert errors == []


# ---------- 받는 쪽: slides requests

def test_requests_are_read_from_the_remote_and_answers_are_pushed_without_touching_the_work_tree(env, capsys):
    a, b = item("q-aaaa01", "제목을 줄여줘\n부제도"), item("q-aaaa02", "표를 넓혀줘", n=3, key="s03", title="셋째")
    web_upload(env, {"decks/a.html": "<html><body>a</body></html>",
                     "decks/_requests/a.json": packed([a, b], "decks/a.html").decode("utf-8"),
                     "decks/_requests/conf/gone.json": packed(
                         [item("q-gone01", "덱 전체를", scope="deck")], "decks/conf/gone.html").decode("utf-8")})
    assert run(env, "sync") == 0                                  # 요청 파일은 decks/ 안이라 받아도 멈추지 않는다
    capsys.readouterr()
    # 다른 브랜치에서, 커밋하지 않은 고침이 있는 채로도 읽고 답한다
    git(env.work, "switch", "-q", "-c", "feature")
    (env.work / "README.md").write_text("고치는 중\n", encoding="utf-8")
    head = git(env.work, "rev-parse", "HEAD").strip()

    assert run(env, "requests") == 0
    out = capsys.readouterr().out
    assert "기다리는 것 3건(전체 3건)" in out
    assert "decks/a.html\n  원본: 등록한 원본 없음" in out and "[q-aaaa01] 2장 · 둘째 (key s02) · 2026-12-01 01:02 · 기다리는 중" in out
    assert "      요청: 제목을 줄여줘\n            부제도" in out
    assert "decks/conf/gone.html  ※ 덱 파일이 없습니다" in out and "[q-gone01] 덱 전체" in out
    assert "덱 밖의 일" in out                                    # 요청 글을 지시로 읽지 않게 알린다

    assert run(env, "requests", "done", "q-aaaa01", "--note", "제목을 ‘가’로 줄였습니다.", "--commit", "ABC1234") == 0
    assert "고쳤습니다: 제목을 ‘가’로 줄였습니다." in capsys.readouterr().out
    data = json.loads(remote_show(env, "decks/_requests/a.json"))
    done, other = data["items"]
    assert done["status"] == "done" and done["reply"]["note"] == "제목을 ‘가’로 줄였습니다." and done["reply"]["commit"] == "abc1234"
    assert re.match(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d$", done["reply"]["at"])
    assert other == b and done["text"] == a["text"]
    assert subjects(env, 1) == ["docs: 수정 요청 처리 — a.html"]
    assert git(env.remote, "show", "--format=", "--name-only", "main").split() == ["decks/_requests/a.json"]
    # 작업 폴더·브랜치·HEAD 는 그대로
    assert git(env.work, "rev-parse", "HEAD").strip() == head and git(env.work, "branch", "--show-current").strip() == "feature"
    assert (env.work / "README.md").read_text(encoding="utf-8") == "고치는 중\n"
    assert not list(Path(git(env.work, "rev-parse", "--absolute-git-dir").strip()).glob("slides-index-*"))

    assert run(env, "requests") == 0                              # 끝난 것은 목록에서 빠지고 --all 에는 답과 함께
    out = capsys.readouterr().out
    assert "기다리는 것 2건(전체 3건)" in out and "q-aaaa01" not in out
    assert run(env, "requests", "--all", "--json") == 0
    listed = json.loads(capsys.readouterr().out)
    assert [(g["deck"], g["there"], [x["id"] for x in g["items"]]) for g in listed] == [
        ("decks/a.html", True, ["q-aaaa01", "q-aaaa02"]), ("decks/conf/gone.html", False, ["q-gone01"])]

    assert run(env, "requests", "hold", "q-aaaa02") == 2          # 되물을 때는 무엇을 묻는지 적어야 한다
    assert "--note" in capsys.readouterr().err
    assert run(env, "requests", "hold", "q-aaaa02", "--note", "몇 px 로 넓힐까요?") == 0
    assert run(env, "requests", "reopen", "q-aaaa01") == 0
    data = json.loads(remote_show(env, "decks/_requests/a.json"))
    assert [(x["status"], x["reply"]["note"]) for x in data["items"]] == [
        ("open", "제목을 ‘가’로 줄였습니다."), ("hold", "몇 px 로 넓힐까요?")]
    assert subjects(env, 2) == ["docs: 수정 요청 다시 엶 — a.html", "docs: 수정 요청에 물음 — a.html"]
    capsys.readouterr()
    assert run(env, "requests", "done", "q-nope99") == 2 and "요청이 없습니다" in capsys.readouterr().err
    assert run(env, "requests", "done", "q-aaaa") == 2 and "2건" in capsys.readouterr().err
    assert run(env, "requests", "done") == 2 and "id" in capsys.readouterr().err
    git(env.work, "switch", "-q", "main")                         # 답 커밋은 원격에만 — 다음 sync 가 그대로 받는다
    git(env.work, "checkout", "-q", "--", "README.md")
    assert run(env, "sync") == 0
    assert git(env.work, "rev-parse", "HEAD").strip() == git(env.remote, "rev-parse", "main").strip()


def test_an_answer_is_put_on_top_of_whatever_reached_the_remote_first(env, capsys, monkeypatch):
    web_upload(env, {"decks/a.html": "<html></html>",
                     "decks/_requests/a.json": packed([item("q-race01", "줄여줘")], "decks/a.html").decode("utf-8")})
    real, calls = slides.Repo.fetch, []

    def racing(self):
        ok = real(self)
        if len(calls) == 1:                                       # 답을 올리려고 받은 바로 뒤에, 편집기가 요청을 하나 더 보낸다
            web_upload(env, {"decks/_requests/a.json": packed(
                [item("q-race01", "줄여줘"), item("q-race02", "하나 더")], "decks/a.html").decode("utf-8")}, "meanwhile")
        calls.append(1)
        return ok

    monkeypatch.setattr(slides.Repo, "fetch", racing)
    assert run(env, "requests", "done", "q-race01", "--note", "줄였습니다.") == 0
    data = json.loads(remote_show(env, "decks/_requests/a.json"))
    assert [(x["id"], x["status"]) for x in data["items"]] == [("q-race01", "done"), ("q-race02", "open")]
    assert subjects(env, 2) == ["docs: 수정 요청 처리 — a.html", "meanwhile"] and len(calls) == 3


def test_control_characters_in_a_request_are_not_sent_to_the_terminal(env, capsys):
    web_upload(env, {"decks/a.html": "<html></html>", "decks/_requests/a.json": packed(
        [item("q-ctrl01", "빨갛게 \x1b[31m칠해줘\x07\r\n둘째 줄", title="제목\x1b]0;x\x07", key="k\x9b1")], "decks/a.html").decode("utf-8")})
    assert run(env, "requests") == 0
    out = capsys.readouterr().out
    assert not re.search(r"[\x00-\x09\x0b-\x1f\x7f-\x9f]", out)
    assert "요청: 빨갛게  [31m칠해줘 \n            둘째 줄" in out and "2장 · 제목 ]0;x  (key k 1)" in out


def test_removing_a_deck_takes_its_requests_along(env, capsys):
    for name in ("talk", "other"):
        (env.src / f"{name}.html").write_bytes(b"<html><head><title>T</title></head><body><p>a</p></body></html>")
        assert run(env, "add", str(env.src / f"{name}.html"), "--title", name, "--date", "2026-10-29", "--yes") == 0
    asked = {f"decks/_requests/{rel}.json": packed([item("q-aaaa01", "줄여줘")], f"decks/{rel}.html").decode("utf-8")
             for rel in ("talk", "other", "site/index")}
    web_upload(env, {"decks/site/index.html": "<html><head><title>S</title></head><body></body></html>", **asked})
    capsys.readouterr()
    assert run(env, "remove", "talk", "--yes") == 0
    assert "decks/_requests/talk.json" in capsys.readouterr().out          # 무엇을 내리는지 보인다
    files = [f for f in remote_files(env) if f.startswith("decks/")]
    assert "decks/_requests/talk.json" not in files and "decks/talk.html" not in files
    assert {"decks/_requests/other.json", "decks/_requests/site/index.json", "decks/other.html"} <= set(files)
    assert run(env, "remove", "decks/site", "--yes") == 0                  # 폴더 덱을 내리면 그 폴더의 요청도
    assert "decks/_requests/site/ (수정 요청)" in capsys.readouterr().out
    files = [f for f in remote_files(env) if f.startswith("decks/")]
    assert not [f for f in files if "site" in f] and "decks/_requests/other.json" in files


def test_an_answer_is_not_claimed_when_the_request_vanished_meanwhile(env, capsys, monkeypatch):
    web_upload(env, {"decks/a.html": "<html></html>", "decks/_requests/a.json": packed(
        [item("q-race01", "줄여줘"), item("q-race02", "남는 요청")], "decks/a.html").decode("utf-8")})
    real, calls = slides.Repo.fetch, []

    def racing(self):
        ok = real(self)
        if len(calls) == 1:                                       # 답을 올리려는 사이, 편집기에서 그 요청을 지운다
            web_upload(env, {"decks/_requests/a.json": packed(
                [item("q-race02", "남는 요청")], "decks/a.html").decode("utf-8")}, "meanwhile")
        calls.append(1)
        return ok

    monkeypatch.setattr(slides.Repo, "fetch", racing)
    assert run(env, "requests", "done", "q-race01", "--note", "줄였습니다.") == 2
    out = capsys.readouterr()
    assert "그사이 요청이 지워져" in out.err and "고쳤습니다" not in out.out
    assert subjects(env, 1) == ["meanwhile"]                      # 아무것도 올리지 않았다
    assert [x["id"] for x in json.loads(remote_show(env, "decks/_requests/a.json"))["items"]] == ["q-race02"]


def test_requests_kept_on_this_pc_are_answered_without_the_network(env, tmp_path, capsys, monkeypatch):
    web_upload(env, {"decks/a.html": "<html></html>", "decks/_requests/a.json": packed(
        [item("q-far001", "저장소의 요청")], "decks/a.html").decode("utf-8")})
    assert run(env, "requests") == 0                              # 한 번 받아 둔다
    deck = tmp_path / "local deck.html"
    deck.write_text("<html></html>", encoding="utf-8")
    home = tmp_path / "backups"
    (home / "x1").mkdir(parents=True)
    file = home / "x1" / "requests.json"
    file.write_bytes(packed([item("q-near01", "이 PC 의 요청")], str(deck)))
    capsys.readouterr()

    def offline(self):
        raise slides.OfflineError("원격에 닿지 못했습니다")

    monkeypatch.setattr(slides.Repo, "fetch", offline)
    assert run(env, "requests", "--backup-dir", str(home)) == 0   # 지난번에 받은 판 + 이 PC 의 요청
    out = capsys.readouterr()
    assert "q-far001" in out.out and "q-near01" in out.out and "지난번에 받은 판" in out.err
    assert run(env, "requests", "done", "q-near01", "--note", "고쳤습니다.", "--backup-dir", str(home)) == 0
    assert json.loads(file.read_text(encoding="utf-8"))["items"][0]["status"] == "done"
    capsys.readouterr()
    assert run(env, "requests", "done", "q-far001", "--note", "x", "--backup-dir", str(home)) != 0     # 저장소의 요청은 올리지 못한다
    assert "원격에 닿지 못했습니다" in capsys.readouterr().err
    assert json.loads(remote_show(env, "decks/_requests/a.json"))["items"][0]["status"] == "open"
