#!/usr/bin/env python3
"""디테일 -> 사건 그림 직행 실험 (컷 대본·콘티를 건너뛴다).

## 왜 있는가

지금 흐름은 씬 -> 디테일 -> 컷 대본 -> 콘티 -> 그림이다. 그런데 컷 대본
단계에서 대사·컷·카메라를 다 못박고 나면, 그림은 그것을 성실히 옮기기만
해서 결과가 평평해진다(실측). 반대로 **디테일을 그대로 그림 모델에게 주고
"이 장면을 웹툰으로 그려라" 하면 훨씬 살아 있는 화면이 나온다** — 대신
장면 하나에 내용이 다 몰려 산만해지거나, 장면별로 따로 그리면 앞뒤 그림이
안 이어진다.

**그래서 한 장이 되는 단위는 장면이 아니라 사건이다.** 장면 하나에는 사건이
여러 개 들어 있다 — "일어난다 / 시계를 본다 / 방을 나간다 / 마주친다 /
인사한다 / 아침을 차린다 / 질문을 받는다" 가 한 장면이었다. 이것을 한 장에
다 그리게 하면 산만해지고, 그렇다고 컷을 하나씩 지정하면 연출을 사람이 다
짜는 것이 된다. 사건에서 끊으면 그림 모델이 사건 하나를 받아 **컷 수·구도·
여백·대사를 스스로 정한다.** 사건을 어떻게 나누고 사건 사이를 어떻게 잇는지는
구체화 단계가 정한다(prompt/detail_prompt, `scenes[].events[]`).

사건 칸이 없는 옛 run 은 장면 하나가 사건 하나로 읽혀(`pages.detail_events`)
예전처럼 장면당 한 장이 나온다.

그 둘을 같이 잡아 보려는 실험이다. 이어짐은 **글로 다 넣는 대신** 세 가지로
붙든다.

1. 고정 앵커 — 그림체·캐릭터 시트는 장면마다 **글자까지 같은 것**이 들어간다.
2. 직전 상태 콜백 — 직전 장면이 "어떻게 끝났는지" 한 줄만 넘긴다.
   (앞 내용을 통째로 다시 주면 다시 산만해진다)
3. 직전 그림 자체를 참조로 — 텍스트로는 못 잡는 조명·각도·인상을 잇는다.
   pageart.draw 가 페이지를 이어 그릴 때 쓰는 방식과 같다.

**첫 장면은 직전 그림이 없으므로 대신 제목을 준다** — 표지처럼 쓸 수 있게.

## 쓰는 법

    python detail_image_test.py --run-id <id> --dry-run   # 프롬프트만 (무료)
    python detail_image_test.py --run-id <id>             # 실제 생성 (과금)
    python detail_image_test.py --run-id <id> --only 2 3  # 그 장면만

결과는 run 폴더의 `detail_images/` 아래에만 쓴다 — 기존 파이프라인의
`pages/`·`board.json` 은 건드리지 않는다. 실험이라서 확정된 것이 아니다.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import time
from pathlib import Path

import imagegen
import imageprompt
import lorebook                                  # noqa: E402
import llm
import charcard
import covercheck
import pagecheck
import pages
import runmeta
import failure
import lang as lang_mod

HERE = Path(__file__).resolve().parent
# 작품이 쌓이는 자리.
#
# **환경변수로 덮을 수 있어야 한다.** 서버(webtoon/be)는 이 하네스를 jar 에서
# 임시 폴더로 풀어서 돌리는데, 그 폴더는 서버가 뜰 때마다 새로 생긴다. 그래서
# 여기가 `HERE/"runs"` 로 고정되면 **재시작하는 순간 만든 작품이 통째로
# 사라지고, 진행 중이던 작업도 이어받을 수 없다**(2026-09-12에 실제로 겪었다 —
# 그리는 도중 서버를 다시 띄우자 그 작업이 영원히 "running" 으로 남았다).
#
# 서버는 NH_RUNS_DIR 로 고정 경로를 넘긴다. 사람이 직접 돌릴 때는 안 주므로
# 예전처럼 하네스 옆 runs/ 를 쓴다.
RUNS_DIR = Path(os.environ.get("NH_RUNS_DIR") or (HERE / "runs"))
PROMPT_DIR = HERE / "prompt"
STAGE = "PAGE_IMAGE"
PAGE_DIR = "pages"



# 그림 모델(OpenAI images.edit)이 받는 프롬프트 최대 길이 — 넘으면 400 으로 그 장이 실패한다.
IMAGE_PROMPT_MAX = 32000


def fit_extra(extra: str, scene_text: str, room: int, run_dir: Path, dry_run: bool = False) -> str:
    """설정집 · 연재 기억이 그림 모델 한도를 넘길 때 — AI 로 이 장면에 필요한 것만 남겨 줄인다(2026-10-26).

    줄여도 넘치거나 AI 를 못 부르면 앞에서부터 자른다(그래도 그 장이 실패하는 것보다 낫다)."""
    if room <= 0:
        return ""
    if not dry_run:
        try:
            import llm
            import run as R
            ask = (R.load_prompt("lore/shrink_prompt").replace("{{LIMIT}}", str(room))
                   + "\n[이 장면]\n" + scene_text + "\n\n[줄일 글]\n" + extra + "\n")
            call = llm.Call("STORY")
            text, meta = call(ask)
            meta["stage"] = "PROMPT_SHRINK"
            R.record(run_dir, meta)
            text = text.strip()
            if text and len(text) <= room:
                log(f"  설정집이 길어 그림 요청 글을 줄였습니다 ({len(extra)}자 → {len(text)}자)")
                return text
        except Exception as exc:  # noqa: 줄이기가 실패해도 그리기는 이어 간다
            log(f"  설정집 줄이기 실패 — 앞에서부터 자릅니다: {exc}")
    return extra[:room]

def log(msg: str) -> None:
    print(msg, flush=True)


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def record(run_dir: Path, call_meta: dict) -> None:
    """호출 하나(성공·실패 상관없이)를 run.py 의 meta.json 에 남긴다.

    run.py 의 record() 와 같은 파일·같은 모양이다 — 나중에 비용을 정산할
    때 이 run이 어느 스크립트로 그렸는지 신경 쓸 필요가 없게 한다.

    쓰는 것은 runmeta 가 한다(파일 잠금) — 장면을 동시에 그리면 프로세스
    여럿이 같은 meta.json 에 쓴다.
    """
    runmeta.append_call(run_dir, call_meta)
    cost = call_meta.get("cost") or {}
    tag = "실패" if call_meta.get("error") else "완료"
    log(f"  [{tag}] {call_meta.get('stage')}  {call_meta.get('provider')}:"
        f"{call_meta.get('model')}  ${cost.get('total', 0):.4f}"
        + (f"  — {call_meta['error']}" if call_meta.get("error") else ""))


def cast_of(detail: dict, run_dir: Path) -> list[dict]:
    """조연 외모. 디테일이 적어 줬으면 그것, 없으면 옛 run 을 위해 콘티에서.

    주인공은 시트가 있어서 매번 같은 사람으로 나오지만 조연은 지정이 없으면
    장면마다 다른 사람이 그려진다 — 그래서 이것도 고정 앵커에 넣는다.
    """
    got = detail.get("cast")
    if not got:
        board = read_json(run_dir / "board.json") or {}
        got = board.get("cast") or []
    # 주인공은 시트로 이미 고정돼 있다 — cast 에 또 있으면 같은 사람을 두 번
    # 적게 되고, 두 설명이 조금이라도 다르면 그림이 흔들린다.
    inp = read_json(run_dir / "input.json") or {}
    return [c for c in got
            if isinstance(c, dict) and (c.get("name") or "").strip()
            and not is_protagonist(inp, c.get("name") or "")]


def co_of(char: dict | None) -> list[dict]:
    """함께 주인공인 사람들(input.json 의 co). 한 명짜리 작품이면 []."""
    return [c for c in ((char or {}).get("co") or [])
            if isinstance(c, dict) and str(c.get("name") or "").strip()]


def protagonist_names(char: dict | None) -> list[str]:
    names = [str((char or {}).get("name") or "").strip()] + [str(c["name"]).strip() for c in co_of(char)]
    return [n for n in names if n]


def _one_person(a: str, b: str) -> bool:
    """장면 단계가 이름을 줄여 쓴다(성을 빼거나 앞 낱말만) — 띄어쓰기를 걷고 한쪽이 다른 쪽에 들면 같은 사람."""
    a, b = re.sub(r"\s+", "", a or ""), re.sub(r"\s+", "", b or "")
    return bool(a and b) and (a == b or (len(a) >= 2 and a in b) or (len(b) >= 2 and b in a))


def is_protagonist(char: dict | None, name: str) -> bool:
    """주인공 가운데 한 사람인가. 한 명짜리 작품은 예전처럼 이름이 글자 그대로 같을 때만."""
    name = (name or "").strip()
    if not co_of(char):
        return bool(name) and name == str((char or {}).get("name") or "").strip()
    return any(_one_person(name, h) for h in protagonist_names(char))


def sheet_stem(name: str) -> str:
    """시트 파일 이름 — run.sheet_stem · own.sheet_file_name · 자바(RunArt)와 같은 규칙."""
    return re.sub(r"[\\/]", "_", (name or "").strip())


def body_sheet(name: str) -> Path | None:
    """옷에 가려 평소 시트에 안 보이는 몸 문신을 보여 주는 시트(수영복 차림). 부르는 쪽이 NH_BODY_SHEETS={"이름": 경로}로 준다.
    옷 시트를 평소 시트에서 옷만 바꿔 그리면 가려져 있던 가슴·팔 문신을 모델이 알 수 없어 맨몸 장면에서 빠졌다(2026-11-26)."""
    try:
        table = json.loads(os.environ.get("NH_BODY_SHEETS") or "{}")
    except ValueError:
        return None
    p = Path(str(table.get(name) or ""))
    return p if str(p) not in ("", ".") and p.is_file() else None


def outfit_sheet(run_dir: Path, name: str, wear_text: str, base: Path, style: str, log=print) -> Path:
    """옷 상태(채팅 만화)별 시트 — 같은 얼굴·머리·체형·문신에 옷만 바꾼 시트를 한 번 그려 두고 같은 옷 장면마다 쓴다.

    시트 그림을 참조로 붙이면 글로 「옷은 옷차림대로」를 몇 번 적어도 시트의 옷(후드 등)이 그대로 나왔다
    (2026-11-19, 스웨터·병원복 장면의 토끼 후드). 그래서 그 장면에 붙이는 시트 자체를 옷에 맞춘다.
    여러 장을 동시에 그리면 같은 옷을 여러 프로세스가 찾는다 — 잠금 파일로 한 번만 그리고 나머지는 기다린다.
    못 그리면 원래 시트를 돌려준다."""
    import hashlib
    import os as _os
    wear_text = (wear_text or "").strip()
    if not wear_text or not base.exists():
        return base
    folder = run_dir / "sheets" / "outfits"
    folder.mkdir(parents=True, exist_ok=True)
    body = body_sheet(name)
    body_tag = f"|{hashlib.md5(body.read_bytes()).hexdigest()[:8]}" if body else ""
    key = hashlib.sha1(f"{name}|{wear_text}|{style}{body_tag}".encode("utf-8")).hexdigest()[:12]
    out = folder / f"{sheet_stem(name)}-{key}.png"
    if out.exists():
        return out
    lock = folder / f"{out.name}.lock"
    try:
        fd = _os.open(lock, _os.O_CREAT | _os.O_EXCL | _os.O_WRONLY)
        _os.close(fd)
    except FileExistsError:
        for _ in range(120):            # 다른 프로세스가 그리는 중 — 최대 4분 기다린다
            if out.exists():
                return out
            if not lock.exists():
                break
            time.sleep(2)
        return out if out.exists() else base
    try:
        prompt = (imageprompt.load_style(style) + "\n\n"
                  "Character reference sheet. Draw exactly the same person as in the attached reference sheet: identical face, "
                  "eyes, eye shape, hair style and color, body type, skin, moles and tattoos in the same places. "
                  f"Change ONLY the clothing. The person now wears: {wear_text}. "
                  "Anything the reference wears that is not part of this clothing (hood, hat, animal ears, ribbons, jacket, accessories) "
                  "is removed — the head shows the bare natural hair. Front full-body view and a face close-up side by side, "
                  "plain white background. No text, no labels, no speech bubbles.")
        if body:
            prompt += ("\n\nThe SECOND attached image shows this same person's body tattoos, drawn on him in swim trunks so every "
                       "tattoo is visible. Wherever skin shows in the new clothing (chest, belly, shoulders, arms, forearms, hands, "
                       "legs), draw exactly those tattoos in the same places, shapes and sizes; anything the clothing covers stays covered. "
                       "Take only the tattoos from the second image — not its clothing, face, pose or drawing style. "
                       "The words written inside tattoos are part of the tattoos, not labels — copy them exactly as written below, "
                       "never invent other words or another language.")
            spec_f = body.with_suffix(".spec.json")
            try:
                tattoos = str(json.loads(spec_f.read_text(encoding="utf-8")).get("tattoos_en") or "").strip() if spec_f.is_file() else ""
            except ValueError:
                tattoos = ""
            if tattoos:
                prompt += "\n\nTattoos (exact):\n" + tattoos
        (folder / f"{out.stem}.prompt.txt").write_text(prompt, encoding="utf-8")
        log(f"[옷 시트] {name} · {wear_text[:40]} 그리는 중" + (" · 몸 문신 시트 같이" if body else ""))
        imagegen.paint("SHEET_IMAGE", prompt, out, refs=[base] + ([body] if body else []), kind=imagegen.SHEET_KIND)
    except BaseException as exc:  # noqa: BLE001 — 못 그리면 원래 시트로
        log(f"[옷 시트] {name} 실패 — 원래 시트로 그린다: {type(exc).__name__}: {str(exc)[:160]}")
    finally:
        lock.unlink(missing_ok=True)
    return out if out.exists() else base


def co_sheets_of(run_dir: Path, char: dict | None) -> list[tuple[dict, Path, dict | None]]:
    """함께 주인공인 사람마다 (그 사람, sheets/<이름>.png, 시트 사양). 그림이 없어도 자리는 돌려준다."""
    out = []
    for one in co_of(char):
        stem = sheet_stem(one["name"])
        out.append((one, run_dir / "sheets" / f"{stem}.png",
                    read_json(run_dir / "sheets" / f"{stem}.spec.json")))
    return out


def cast_sheets_of(run_dir: Path, char: dict | None = None) -> dict[str, Path]:
    """뽑아 둔 조연 시트(#548) — {이름: sheets/<이름>.png}. 없으면 빈 dict.
    함께 주인공인 사람의 시트도 같은 폴더에 있다 — 그건 주인공 시트라 여기서 뺀다."""
    folder = run_dir / "sheets"
    if not folder.is_dir():
        return {}
    co = {sheet_stem(c["name"]) for c in co_of(char)}
    return {p.stem: p for p in sorted(folder.glob("*.png")) if p.stem and p.stem not in co}


# 장 하나에 붙일 조연 시트 상한. 주인공 시트 1 + 조연 2 + 직전 장 1 = 참조 4장.
# 더 붙이면 이미지 모델이 참조를 "고칠 그림"으로 읽어 장면이 흐려진다.
CAST_SHEET_LIMIT = 2


def cast_sheets_in_scene(sheets: dict[str, Path], scene: dict, limit: int = CAST_SHEET_LIMIT) -> list[str]:
    """이 장면 글에 이름이 나오는 조연만 — 시트가 있는 조연 중에서. 순서는 시트 이름순.
    limit — 주인공 시트가 여럿이면 그만큼 줄여서 받는다(참조 넷 한도)."""
    if not sheets or limit <= 0:
        return []
    hay = " ".join(str(scene.get(k) or "") for k in ("where", "what", "acting", "look", "prev", "ends", "user_text"))
    out = []
    for name in sheets:
        first = name.split()[0] if name.split() else name
        if name in hay or (first and first in hay):
            out.append(name)
    return out[:limit]


def cast_sheet_block(names: list[str]) -> str:
    """인물 절 뒤에 붙는 「조연 시트」 — 첨부한 조연 시트를 따르라는 한 줄씩."""
    if not names:
        return ""
    lines = ["## 조연 시트 (주인공 시트 다음에 붙은 그림들)",
             "아래 인물은 첨부한 조연 시트를 따른다 — 얼굴·머리·옷차림을 시트 그대로, 이 화 내내 같은 사람으로 그린다."]
    lines += [f"{name} — 첨부한 조연 시트를 따른다." for name in names]
    return "\n".join(lines)


REF_LIMIT = 4
"""장 그림 한 장에 붙이는 참조 그림 수의 한도 — 시트들 + 직전 장. 위 CAST_SHEET_LIMIT 주석과 같은 이유다."""


def _name_keys(name: str) -> list[str]:
    """장면 글에서 이 사람을 찾을 말 — 이름 전체, 앞 낱말, 성을 뺀 이름(세 글자 이름)."""
    name = (name or "").strip()
    words = name.split()
    keys = [name] + ([words[0]] if words else [])
    keys += [w[1:] for w in words if len(w) == 3]
    return [k for k in dict.fromkeys(keys) if len(k) >= 2]


def protagonists_in_scene(char: dict | None, scene: dict) -> list[int]:
    """이 장면 글에 이름이 나오는 주인공 — 0 이 첫 주인공, 1 부터 함께 주인공. 주인공 순서대로.

    아무도 안 나오면 첫 주인공 하나(장면 글이 이름 없이 「주인공」으로만 쓴 경우)."""
    hay = " ".join(str(scene.get(k) or "") for k in ("where", "what", "acting", "look", "prev", "ends", "user_text"))
    names = protagonist_names(char)
    hit = [i for i, n in enumerate(names) if any(k in hay for k in _name_keys(n))]
    return hit or [0]


def sheet_plan(char: dict | None, scene: dict | None) -> tuple[list[int], int]:
    """이 장에 붙일 주인공 시트(주인공 번호, 순서대로)와 조연 시트에 남는 자리.

    - 주인공이 한 명이면 예전 그대로다 — 첫 주인공 시트 하나 + 조연 시트 CAST_SHEET_LIMIT.
    - 여럿이면 장면 글에 이름이 나오는 주인공만 붙인다(조연 시트를 고르는 cast_sheets_in_scene 와 같은 방식).
      직전 장 자리 하나를 빼고 남는 자리를 주인공 시트가 먼저 쓰고, 조연 시트는 남는 자리만.
    - 표지(scene 이 None)는 주인공 전원 — 직전 장이 없으니 넷까지. 표지에는 조연 시트를 안 붙인다.
    """
    co = co_of(char)
    if not co:
        return ([0], CAST_SHEET_LIMIT) if scene is not None else ([0], 0)
    if scene is None:
        return list(range(len(co) + 1))[:REF_LIMIT], 0
    room = REF_LIMIT - 1
    who = protagonists_in_scene(char, scene)[:room]
    return who, min(CAST_SHEET_LIMIT, room - len(who))


# 옷·차림에 해당하는 고정 요소를 알아보는 낱말 — 장면에 옷 상태(wear)가 있으면 그 사람의 이런 요소는 빼고 넣는다.
_CLOTHES_WORDS = ("후드", "리본", "프릴", "소매", "옷", "셔츠", "재킷", "자켓", "블라우스", "원피스", "드레스", "정장", "넥타이",
                  "모자", "코트", "신발", "구두", "스커트", "치마", "바지", "잠옷", "카디건", "가디건", "스웨터", "니트", "단추",
                  "레이스", "베일", "앞치마", "제복", "교복", "후디", "패딩", "양말", "스타킹", "hood", "dress", "suit", "shirt",
                  "jacket", "coat", "skirt", "pajama", "sweater", "ribbon", "frill")


def _without_clothes(spec: dict | None, name: str, wear: dict | None) -> dict | None:
    """장면에 이 사람의 옷 상태가 적혀 있으면 시트 사양의 옷 요소를 뺀다(얼굴·머리·체형·문신만 남긴다).
    시트의 옷이 「고정 요소(반드시 그대로)」로 여러 번 들어가 옷차림 지시를 이겼다(2026-11-19, 병원복·스웨터 장면의 토끼 후드)."""
    if not spec or not wear or not str(wear.get(name) or "").strip():
        return spec
    keep = [d for d in (spec.get("design_details") or []) if not any(w in str(d).lower() for w in _CLOTHES_WORDS)]
    props = [d for d in (spec.get("props") or []) if not any(w in str(d).lower() for w in _CLOTHES_WORDS)]
    return {**spec, "design_details": keep, "props": props}


def _desc_without_clothes(desc: str, name: str, wear: dict | None) -> str:
    """옷 상태가 있는 장면에서는 인물 설명 가운데 「평소 즐겨 입는 옷」 문장을 그림 프롬프트에서만 뺀다.
    설명의 「토끼 귀 달린 분홍 후드를 즐겨 입는다」가 스웨터 장면에 후드를 다시 불렀다(2026-11-19, 로판 시험)."""
    if not desc or not wear or not str(wear.get(name) or "").strip():
        return desc
    parts = re.split(r"(?<=[.。])\s+", desc)
    return " ".join(x for x in parts if not ("입" in x and any(w in x.lower() for w in _CLOTHES_WORDS)))


def character_block(char: dict | None, spec: dict | None, cast: list[dict], co=(), attached=None, wear=None) -> str:
    """장면마다 **글자까지 같게** 들어가는 인물 고정 앵커.

    외모(시트)와 설명(사용자가 적은 원문)은 서로 다른 역할이다 — 시트가 있어도
    설명은 같이 붙인다. 안 그러면(#475) 주인공은 시트만 쓰는 정상 경로에서
    사용자가 적은 내용이 그림 프롬프트에 아예 도달하지 못한다.
    """
    lines = []
    desc = ""
    if char:
        desc = (char.get("description") or "").strip()
        # 고른 캐릭터 카드(#458)의 종·세계를 앞에 둔다 — 원래 설명만 보면
        # 카드가 바꿔 놓은 종(사람 → 검은여우)을 놓치고 사람으로 그린다.
        card = charcard.short(charcard.for_story(char))
        desc = f"{card}. {desc}" if card and desc else (card or desc)
    if spec:
        lines.append(imageprompt.sheet_line(_without_clothes(spec, str((char or {}).get("name") or ""), wear)))
        desc = _desc_without_clothes(desc, str((char or {}).get("name") or ""), wear)
        if desc:
            lines.append(f"- 설명: {desc}")
    elif char:
        who = (char.get("name") or "").strip()
        lines.append(f"{who} — {desc}" if desc else who)
    if char:
        for k, v in (char.get("fields") or {}).items():
            lines.append(f"- {k}: {v}")
    # 함께 주인공인 사람(co: [(그 사람, 시트 사양)]) — 첫 주인공과 같은 모양으로 한 사람씩.
    for one, one_spec in co:
        one_desc = (one.get("description") or "").strip()
        one_card = charcard.short(charcard.for_story(one))
        one_desc = f"{one_card}. {one_desc}" if one_card and one_desc else (one_card or one_desc)
        one_desc = _desc_without_clothes(one_desc, str(one.get("name") or ""), wear)
        if one_spec:
            lines.append(imageprompt.sheet_line(_without_clothes(one_spec, str(one.get("name") or ""), wear)))
            if one_desc:
                lines.append(f"- 설명: {one_desc}")
        else:
            lines.append(f"{one['name']} — {one_desc}" if one_desc else one["name"])
        for k, v in (one.get("fields") or {}).items():
            lines.append(f"- {k}: {v}")
    for one in cast:
        lines.append(f"{one['name']} — {(one.get('appearance') or '').strip()}")
    lines = [ln for ln in lines if ln and ln.strip()]
    if not lines:
        return ""
    if co:
        names = [str((char or {}).get("name") or "").strip()] + [str(o["name"]).strip() for o, _ in co]
        on = [names[i] for i in (attached if attached is not None else range(len(names))) if i < len(names)]
        which = (f"첨부한 첫 그림이 {on[0]}의 시트다." if len(on) == 1
                 else f"첨부한 그림 가운데 앞의 {len(on)}장이 이 순서대로 {', '.join(on)}의 시트다.")
        follow = ("얼굴·머리·체형·문신은 자기 시트를 그대로 따르고, 옷은 장면의 [옷차림]을 따른다. 서로의 얼굴·머리를"
                  if wear else "자기 시트를 그대로 따르고, 서로의 얼굴·머리·옷차림을")
        head = (f"주인공은 {len(names)}명이다 — {', '.join(names)}. {which} 시트가 붙은 주인공은 {follow} "
                "섞거나 바꿔 그리지 않는다. 시트가 안 붙은 주인공이 이 장에 나오면 아래 설명대로 "
                "그린다. 아래 인물은 이 화 내내 같은 사람으로 그린다. ")
    else:
        head = "주인공은 첨부한 시트를 그대로 따른다. 아래 인물은 이 화 내내 같은 사람으로 그린다. "
    return ("## 인물 (외모는 장면이 바뀌어도 그대로다)\n"
            + head +
            "장면 내용에 「시트와 다른 것」이 적혀 있으면 그 장면에서는 그것이 시트보다 먼저다.\n"
            "설명에 적힌 내용이 지금 장면 상황과 관련 있으면 그 인물의 행동·표정·대사로 "
            "자연스럽게 드러나야 한다. 관련 없으면 억지로 끼워 넣지 않는다.\n"
            + "\n".join(lines))


def fixed_block(fixed) -> str:
    """이 화 안에서 장마다 같아야 하는 것 — scene_prompt 의 「이 화의 고정 설정」.

    장면을 동시에 그리면 옆 장을 못 보니, 그림 속 이름(간판·로고)을 장마다
    따로 지어낸다. 옷·소지품은 장면마다 「겉모습·소지품·동행」(look, #508)이 맡는다. 모든 장(표지 포함)에 **글자까지 같은 목록**을 넣어
    그 빈칸을 없앤다. 옛 run(이 칸이 없음)은 빈 문자열이라 프롬프트가 안 바뀐다.
    """
    lines = [str(x).strip() for x in (fixed or []) if str(x).strip()]
    if not lines:
        return ""
    return ("## 이 화 내내 같은 것 (모든 장이 이 목록을 똑같이 받는다)\n"
            "그림 속 글자(간판·로고·명찰·옷에 새긴 글자)로 이름이 보이면 아래 이름을 "
            "글자 그대로 쓴다(없던 간판·명찰을 새로 만들어 넣으라는 뜻은 아니다).\n"
            + "\n".join(f"- {ln}" for ln in lines))


def build_cover_prompt(*, title: str, genre: str, intro: str,
                       char: dict | None, spec: dict | None, cast: list[dict],
                       style: str, fixed_names=(), lang: str = "ko", co=(), attached=None) -> str:
    """표지 한 장. 컷을 나누지 않는 **한 장짜리 그림**이라 프롬프트 파일부터 다르다
    (`prompt/cover_prompt`).

    예전에는 장면 페이지용 고정 블록(`image_prompt.<provider>` — "세로 웹툰
    페이지를 그린다 · 컷을 위에서 아래로 · 대사를 말풍선에") 뒤에 "이건
    표지다" 한 절을 덧붙이고, 1장면의 사건·대사까지 붙여 줬다. 모델은 분량이
    큰 앞쪽을 따라 **1장면을 네 컷 페이지로 그리고 제목은 빼먹었다**
    (2026-09-30, run 20260930T212420-43e5c0). 그래서 페이지 지시는 아예 안
    싣고, 그림체·인물만 같은 것을 쓴다. 장면 대신 이 작품 소개(`intro`)를
    준다 — 표지가 보여줄 것은 한 순간이 아니라 주인공의 처지다.

    장면 페이지는 detail_image_prompt 의 {{LANGUAGE_LINE}} 으로 글자 언어를 받는데
    표지 제목은 여기서 따로 못 박는다 — 안 적으면 한국어 지시문을 보고 영어
    제목을 한국어로 옮겨 그린다.
    """
    path = PROMPT_DIR / "cover_prompt"
    if not path.exists():
        raise SystemExit(f"프롬프트가 없습니다: {path}")
    text = path.read_text(encoding="utf-8")

    lines = [f"제목(이 글자 그대로 그린다): {title}" if title else ""]
    if lang != "ko":
        name = lang_mod.LANG_NAMES.get(lang, lang)
        lines.append(f"제목은 {name}다. 한국어나 다른 언어로 옮기지 않고 위에 적힌 "
                     f"{name} 글자를 그대로 쓴다.")
    if genre:
        lines.append(f"장르(분위기만 잡는다 — 그림 안에 글자로 쓰지 않는다): {genre}")
    if intro:
        lines += ["", "이 작품 소개 (이 안의 사건을 그리는 것이 아니다 — 주인공이 "
                      "어떤 처지인지 읽어 내는 데만 쓴다):", intro]
    work = "\n".join(x for x in lines if x is not None).strip()

    return (imageprompt.apply_style_sections(text, style)
            .replace("{style}", imageprompt.load_style(style))
            .replace("{people}", character_block(char, spec, cast, co, attached))
            .replace("{fixed}", fixed_block(fixed_names))
            .replace("{work}", work))


def page_path(run_dir: Path, page_no: int) -> Path:
    """페이지 번호는 1부터다 — **1 이 표지**, 2 부터가 장면이다.

    기존 콘티 흐름과 **같은 이름·같은 자리**에 쓴다(pageart.page_path 와 동일).
    그래야 둘러보기·편집실·굽기가 이 결과를 그대로 읽는다 — 제품 쪽 코드를
    한 줄도 안 고치고 붙이려는 것이 이 규칙의 이유다.
    """
    return run_dir / PAGE_DIR / f"page{page_no:02d}.png"


def scene_context() -> str:
    """그림 프롬프트에 장면을 몇 개 주는가. `one`(기본) 또는 `all`.

    **기본값을 `one` 으로 바꿨다(2026-09-19).** 장면 전체를 다 주던 `all` 은
    페이지마다 이야기가 도입부로 되돌아가는 문제가 실측으로 확인됐다 — 같은
    이야기·같은 캐릭터 시트로 `all` 과 `one` 을 제품과 같은 조건(자바처럼
    페이지 4장을 프로세스 4개로 동시에 그림)에서 견줘서, 전체 검수의 `opens`
    판정(이 장 나레이션 첫 줄이 앞에 이미 나왔는가)이 `all` 에서는 뒤 세 장
    전부 "이미"(되돌아감)로 나왔고 `one` 에서는 전부 "처음"으로 바뀌는 것을
    확인했다(run 20260919T022231-383b4b vs -concurrent, 비교 결과는
    `webtoon/ai/work/compare-scene-context/`).

    **기본값은 코드에 둔다** — `.env` 는 jar 에 안 실려서 서버에서는
    통째로 사라진다(webtoon/CLAUDE.md). `NH_SCENE_CONTEXT=all` 을 주면
    예전 방식(장면 전체)으로 되돌릴 수 있다 — 되돌릴 일이 생기면 여기를
    다시 볼 것.
    """
    want = (llm.env("NH_SCENE_CONTEXT") or "").strip().lower()
    return "all" if want == "all" else "one"


def opens_at(scenes: list[dict], scene_no: int) -> str:
    """장면 `scene_no` 가 시작하는 자리 — 그 장면 자신의 「직전 상태」.

    1번 장면은 「직전 상태」가 "없음" 이라, 대신 그 장면 자체의 장소·상황을
    쓴다(scenelink.opens_at 과 같은 역할, scenes.json 형태에 맞춘 것).
    """
    scene = scenes[scene_no - 1] if 0 < scene_no <= len(scenes) else {}
    opens = (scene.get("prev") or "").strip()
    if opens and opens not in ("없음", "없음."):
        return opens
    return " — ".join(x for x in (scene.get("where"), scene.get("what")) if x)


def narration_of(scenes: list[dict], scene_no: int) -> list[str] | None:
    """장면 `scene_no` 에 정해 둔 나레이션 글자.

    None 이면 장면 단계가 정하지 않은 것(옛 scenes.json) — 예전처럼 그림 모델이
    정한다.
    """
    scene = scenes[scene_no - 1] if 0 < scene_no <= len(scenes) else {}
    got = scene.get("narration")
    if not isinstance(got, list):
        return None
    return [t for t in got if isinstance(t, str) and t.strip()]


def build_continue_prompt(direction: dict, scenes: list[dict], char: dict | None,
                          spec: dict | None, cast: list[dict], *, scene_no: int,
                          has_prev: bool, fixed_names=(), lang: str = "ko", lore: str = "",
                          cast_sheet_names=(), narration_none: bool = False, co=(), attached=None) -> str:
    """scenes.json(scene_prompt 의 산출물)만으로 씬 하나를 그린다.

    narration_none : 나레이션 단계(run.stage_narration)가 따로 돌았으면 참. 지금은 쓰지
    않는다 — 장면 단계든 나레이션 단계든 나레이션 칸이 빈 목록이면 「이 장은 나레이션
    없음」으로 그린다. 칸 자체가 없는 옛 scenes.json 만 그림 모델이 정한다.

    fixed_names : scenes.json 의 「이 화의 고정 설정」. 인물 절 바로 뒤에 붙는다
    (`fixed_block`). 없으면(옛 run) 아무것도 안 붙는다.

    씬 하나 = 이미지 하나. 각 장면 dict 에 이미 「직전 상태」·「끝나는 상태」가
    있다(scene_prompt 가 선택된 스토리를 장면으로 쪼갤 때 같이 정해 둔다) —
    그래서 이 함수는 그것을 그대로 읽기만 한다. 앞 장 그림이 없어도(장면을
    동시에 그려도) 이 두 지점이 이어짐을 대신한다.

    {style} 자리는 호출부(draw_continue)가 채운다.
    """
    path = PROMPT_DIR / "detail_image_prompt"
    if not path.exists():
        raise SystemExit(f"프롬프트가 없습니다: {path}")
    text = path.read_text(encoding="utf-8")

    title = (direction.get("title") or "").strip()
    genre = (direction.get("genre") or "").strip()

    lines = ["## 이 화 전체 줄거리 (지금 그릴 자리는 아래 「장면 내용」이 정한다)", ""]
    if title or genre:
        lines.append(f"[작품] {title}" + (f" · {genre}" if genre else ""))
    if scenes and scene_context() == "one":
        # 지금 그릴 장면 하나만 준다. 앞뒤를 안 보여주면 그림 모델이 이
        # 장면을 **화 전체의 요약**으로 그리지 않고 그 순간만 그리는지
        # 보려고 둔 자리다(2026-09-19 비교 실험). 기본값은 아니다 —
        # 켜려면 `.env` 에 `NH_SCENE_CONTEXT=one`.
        one = scenes[scene_no - 1] if 0 < scene_no <= len(scenes) else {}
        lines += ["", "[이 장에서 그릴 장면]", (one.get("what") or "").strip(),
                  "", "앞뒤 장면은 주지 않는다. 이 한 순간만 그린다 — 화 전체를 "
                  "요약하거나 앞에서 이미 지나온 상황을 다시 설명하지 않는다."]
        fixed = narration_of(scenes, scene_no)
        if scene_no > 1 and fixed is None:
            # 나레이션 이어쓰기. 지금 나오는 것이 장마다 도입부로 되돌아가서,
            # 독자가 같은 설명을 네 번 읽는다(2026-09-19 전체 검수가 3·4·5
            # 페이지를 그렇게 잡았다). 무엇을 쓸지는 안 정해 준다 — 어디서부터
            # 쓰는지만 못 박는다.
            lines += ["", "[나레이션] 앞 장이 이미 설명한 것을 다시 설명하지 "
                      "않는다. 독자는 앞 장을 읽고 여기로 왔다 — 상황을 다시 "
                      "깔지 말고, 앞 장 마지막 줄 다음에서 이어 쓴다. 이 장에서 "
                      "처음 알게 되는 것만 적는다. 무슨 말을 쓸지는 네가 정한다."]
    elif scenes:
        lines += ["", "[장면들 — 순서대로 일어나는 사건들이다]"]
        # 한 화가 길면(화를 합쳐 30장이 넘는 경우) 모든 장면 요약이 32,000자 한도에 닿는다 —
        # 그릴 자리 앞뒤 10장면만 준다.
        lo, hi = (1, len(scenes)) if len(scenes) <= 24 else (max(1, scene_no - 10), min(len(scenes), scene_no + 10))
        if lo > 1:
            lines.append(f"(앞의 {lo - 1}장면 생략)")
        for i, s in enumerate(scenes, 1):
            if not lo <= i <= hi:
                continue
            mark = " ← 이 장에서 그릴 자리" if i == scene_no else ""
            summary = s.get("what") or ""
            lines.append(f"{i}. {summary}{mark}")
    if lore:
        # 이 장면 글에 등장한 세계 재료(#502). 그림에 보이는 물건·장소가 그 세계의
        # 것으로 그려지게 한다. 장면 글 바로 위에 두어 데이터와 떨어지지 않게 한다.
        lines += ["", lore]
    con = "\n".join(lines)

    scene = scenes[scene_no - 1] if 0 < scene_no <= len(scenes) else {}
    first = scene_no == 1
    last = scene_no == len(scenes)
    ends = (scene.get("ends") or "").strip()
    opens = opens_at(scenes, scene_no)

    # 이 장면이 화 전체에서 어느 자리인지 — 프롬프트 맨 위, 실제 장면
    # 데이터 바로 옆에 짧게 박는다. 같은 말이 파일 앞쪽(4-1 등)에도
    # 있지만, 실측으로 확인된 문제는 그 설명이 실제 데이터와 너무 멀리
    # 떨어져 있으면 지켜지지 않는다는 것이었다 — 그래서 여기서 한 번
    # 더 짧게 못박는다.
    if first:
        role = ("이 화의 첫 장면 — 독자가 이 작품을 처음 여는 순간이다. "
                "인물의 이름·장소·상황을 나레이션·대사·시각 단서 중 하나로 "
                "반드시 드러낸다.")
    elif last:
        role = ("이 화의 마지막 장면 — 지금 장면을 마무리하며, 다음 화가 궁금해지는 "
                 "여운으로 끝낸다. 나레이션·대사는 문장을 끝까지 맺는다.")
    else:
        role = "중간 장면 — 앞 장면에서 자연스럽게 이어받아 진행한다."

    # 사용자가 고친 글(#548)이 있으면 첫 줄이 이 장의 한 줄 요약이다 — AI 가 적은
    # 「벌어지는 일」과 어긋나면 안 되므로 그쪽을 쓰지 않는다.
    headline = ((scene.get("user_text") or "").strip().splitlines() or [""])[0] \
        if (scene.get("user_text") or "").strip() else scene.get("what", "")
    lines = [f"[이 페이지의 역할] {role}", "",
             (f"위 목록의 {scene_no}번 장면 자리를 그린다: "
              if scene_context() == "all" else "이 장면을 그린다: ")
             + f"\"{headline}\"", ""]
    # 사용자가 장면 글을 직접 고쳤으면(#548, scenes.json 의 user_text) 그 글이
    # 「장면 내용」이다. 적힌 것은 그대로 따르고 적히지 않은 것은 그림 모델이
    # 정한다 — 컷 수·카메라·대사를 억지로 다 적게 하지 않는 이유다. user_text 가
    # 없는 장면은 아래 예전 길 그대로다.
    user_text = (scene.get("user_text") or "").strip()
    if user_text:
        lines += ["[장면 내용 — 사용자가 적었다. 적힌 것은 그대로 따르고, 적히지 않은 것은 네가 정한다]",
                  user_text, ""]
    if scene.get("where") and not user_text:
        lines += [f"[장소와 상황] {scene['where']}", ""]
    if scene.get("acting") and not user_text:
        lines += [f"[인물의 행동과 표정] {scene['acting']}", "",
                  "  말풍선 꼬리는 그 대사를 말한 인물의 입을 향한다 — 위 글에서 대사 앞에 적힌 이름이 말한 사람이다. "
                  "듣는 사람 쪽으로 꼬리를 두지 않는다. 말한 사람이 컷 밖에 있으면 꼬리를 그 사람이 있는 쪽 컷 가장자리로 둔다.", ""]
    wear = scene.get("wear") if isinstance(scene.get("wear"), dict) else {}
    if wear:
        # 옷 상태(채팅 만화, 2026-11-19). 장면 글 단계가 장면마다 저장하고 안 바뀐 사람은 앞 장면 옷을 물려받는다.
        # 이 칸이 없으면 그림 모델이 시트의 옷으로 되돌아갔다(병원복을 입은 장면에서 시트의 토끼 후드가 나옴).
        text_all = " ".join(str(scene.get(k) or "") for k in ("where", "what", "acting", "user_text"))
        # 장면 글은 「코하루」처럼 이름 한쪽만 쓰는 일이 많다. 전체 이름만 찾으면 그 인물이 목록에서 빠져
        # 시트 옷으로 되돌아갔다(2026-12-05). 괄호 꼬리표를 뗀 이름의 두 글자 이상 조각이 보여도 나온 것으로 본다.
        def _named(k: str) -> bool:
            parts = [p for p in re.sub(r"\(.*?\)", " ", k).split() if len(p) >= 2]
            return k in text_all or any(p in text_all for p in parts)
        here = {k: v for k, v in wear.items() if _named(k)} or wear
        lines += ["[옷차림 — 이 장면에서 인물이 지금 입고 있는 옷. 시트의 옷보다 먼저다]"]
        lines += [f"{k}: {v}" for k, v in here.items()]
        lines += ["  시트는 얼굴·머리·체형·문신을 맞추는 데만 쓴다. 옷은 위에 적힌 대로 그리고, 시트의 옷을 그리지 않는다. "
                  "위 인물 절의 「고정 요소」「시트를 그대로 따른다」에 들어 있는 옷·겉옷·모자·후드·귀 달린 옷·신발도 "
                  "이 장면에서는 이 옷차림으로 바뀐다 — 여기 적히지 않은 모자·후드는 그리지 않는다.", ""]
    always = [t for t in (scene.get("always") or []) if isinstance(t, str) and t.strip()]
    if always:
        # 인물 설명 한가운데 묻힌 규칙(손바닥 문신 없음 등)은 그림 모델이 놓쳤다(2026-11-19). 장면 글 옆에 따로 둔다.
        lines += ["[늘 지킬 것 — 컷마다]"] + always + [""]
    look = (scene.get("look") or "").strip()
    if look and not user_text and look not in ("시트 그대로", "시트 그대로.", "없음", "없음."):
        # 시트와 달라진 겉모습(#147). 시트는 매 장 다시 붙어서, 여기 안 적으면
        # 젖은 머리·벗은 외투·든 물건이 다음 장에서 시트로 되돌아간다. 장면
        # 데이터 바로 옆에 둔다 — 멀리 있는 지시는 안 지켜진다(위 주석과 같다).
        lines += [f"[이 장면에서 시트와 다른 것 — 겉모습·소지품·동행] {look}",
                  "  시트는 기본 외형이고, 이 장면에서는 위에 적힌 차이가 시트보다 먼저다. "
                  "여기 적히지 않은 것은 시트 그대로 그린다.", ""]
    fixed = narration_of(scenes, scene_no)
    if fixed:
        # 나레이션 재료는 장면 단계(scene_prompt)에서 글 모델이 화 전체를 한 번에
        # 읽고 쓴 것이다. 그림 모델에게 "무슨 말을 쓸지는 네가 정한다" 라고 맡기던
        # 때는 뜻이 잡히지 않는 격언투 문장이 장마다 붙었고, 용어를 비슷한 다른
        # 낱말로 바꿔 적었다(2026-09-30, run 20260930T220006-0ca73c — 본문의
        # 「파혼」이 그림에서 「파문」이 됐다).
        #
        # **넣을지는 그림 모델이 고른다.** 글 모델이 나레이션과 대사를 다 정하게
        # 해 봤더니 대사가 설명조가 되고 남은 상자가 격언으로 채워졌다(같은 날
        # 2차 실험). 그래서 대사는 그림 모델에게 두고, 나레이션은 쓸 수 있는
        # 글만 준다 — 그림·대사가 이미 전하면 빼고, 넣으면 글자 그대로.
        # 장면 데이터 바로 옆에 둔다 — 멀리 있는 지시는 안 지켜진다.
        # 번호·기호를 붙이지 않는다 — 「1.」 을 붙여 줬더니 상자에 번호까지 그대로
        # 찍혔다(같은 날 page02). 한 줄이 상자 하나다.
        lines += ["[나레이션 — 쓸 수 있는 글. 아래 한 줄이 상자 하나다]"]
        lines += list(fixed)
        lines += ["  상자에는 위 줄의 글자만 넣는다. 번호·기호·따옴표를 앞뒤에 붙이지 "
                  "않는다. 각 상자는 넣는 것이 기본이다. 이 페이지의 그림이나 대사가 이미 "
                  "같은 것을 전하면 뺀다. 넣는다면 한 글자도 바꾸지 않고, 적힌 순서대로 "
                  "위에서 아래로 놓는다. 여기 없는 나레이션 문장은 새로 만들지 않는다 — "
                  "그림과 대사로 다 전해지면 위 글을 다 빼도 된다.", ""]
    elif fixed == []:
        # 나레이션 단계나 장면 단계가 이 장은 상자가 필요 없다고 판단한 경우. 장면 단계가
        # 나레이션 칸을 비운 것도 같다 — 예전엔 나레이션 단계가 돌았을 때만 이 줄을 붙여서,
        # Gemini 가 칸을 비운 장(2026-10-27 로컬 1화)에서 그림 모델이 대사를 상자에 다시
        # 적어 같은 말이 두 번 나왔다. narration_of 가 None(옛 scenes.json)이면 여기 안 온다.
        # 이 줄이 없으면 앞의
        # 「나레이션 상자는 기본으로 넣는다」만 남아 그림 모델이 나레이션을 지어 넣는다 —
        # 격언투 상자가 붙던 바로 그 경로다(위 주석, 2026-10-13 그려서 확인).
        lines += ["[나레이션 — 이 장은 없다]",
                  "  이 장에는 나레이션 상자를 넣지 않는다. 그림과 말풍선으로만 전한다. "
                  "앞의 「나레이션 상자는 기본으로 넣는다」보다 이것이 먼저다.", ""]
    lines += [
        (f"[이 화가 열리는 자리 — 여기서부터 그린다] {opens}" if first else
         f"[여기서부터 그린다 — 앞 장이 끝난 자리다] {opens}"),
        "",
        f"[여기서 끝낸다 — 다음 장이 이어받을 자리다] {ends}",
        "",
    ]
    if (llm.env("NH_NEXT_SCENE") or "").strip() and not last and scene_no < len(scenes):
        # 채팅 만화: 그림 모델이 다음 장을 몰라서 다음 장의 일(달려와 안기기 등)을
        # 이 장에 미리 그려 버렸다(2026-11-18). 다음 장의 첫 일을 알려 주되 그리지 말라고 못박는다.
        nxt = scenes[scene_no]
        lines += [f"[다음 장에서 일어나는 일 — 이 장에서는 아직 일어나지 않았다. 그리지 않는다] "
                  f"{(nxt.get('what') or '').strip()}",
                  "  이 장의 인물 자리·거리·자세는 다음 장의 일이 이제 막 시작될 수 있는 상태로 둔다.", ""]
    lines += [
        "**다른 장면들은 지금 동시에 그려지고 있다.** 위 두 지점이 앞뒤 장과 "
        "맞물리는 자리다 — 옆 장의 그림을 보고 맞추는 것이 아니라 이 글에 "
        "맞춘다.",
        "",
        ("- 「여기서부터」가 이 화의 첫 장면이다. 여기부터 그린다."
         if first else
         "- 「여기서부터」는 앞 장이 이미 그린 순간이다. 그 순간을 다시 그리지 "
         "말고, 거기서 곧바로 이어지는 다음 순간부터 그린다."),
        "- 「여기서 끝낸다」는 이 장의 마지막이다. 그 지점이 화면에 나오는 "
        "데서 끊는다. 더 나아가면 다음 장과 같은 순간을 두 번 그리게 된다.",
        ("- 그 사이를 컷 몇 개로 어떻게 보여줄지, 무슨 대사를 넣을지는 **네가 "
         "정한다.** 나레이션은 위 「쓸 수 있는 글」 안에서만 고른다."
         if fixed else
         "- 그 사이를 컷 몇 개로 어떻게 보여줄지, 무슨 대사를 넣을지는 전부 "
         "**네가 정한다.**"),
        "- 나레이션이나 대사를 쓴다면 이 페이지 안에서 문장을 끝까지 완결한다. "
        "말줄임표나 접속사로 걸쳐 놓은 채 페이지를 끝내지 않는다.",
        # 대사는 정해 주지 않는다 — 다만 장 검수의 「침묵」(pagecheck: 장면 글이 말 없는 장으로 정하지 않았는데
        # 말풍선 0개면 다시 그림)과 같은 기준을 그리는 쪽에도 준다. 전에는 「침묵이 연출로 읽히면 된다」고 열어 둬서
        # 검수와 어긋났고, Flare 는 그 틈으로 말 없는 장을 자주 그려 다시 그리기가 늘었다(11/06~07 첫 검수 28%).
        "- **장면 글이 이 장을 말 없는 장면으로 정하지 않았다면, 이 장에는 인물의 목소리(말·속마음·혼잣말)가 "
        "말풍선으로 들어간다.** 그림과 나레이션만으로 상황이 이해되더라도 마찬가지다 — 한 장 내내 말이 없으면 "
        "독자는 그 침묵을 연출이 아니라 빠진 것으로 읽는다. 무슨 말을 할지는 장면 글과 인물에 맞게 네가 정한다.",
        "- 그 밖에도 인물이 말을 해야 자연스러운 순간은 말 없이 두지 않는다.",
    ]
    scene_instr = "\n".join(lines)
    if has_prev:
        scene_instr += ("\n\n첨부한 직전 그림이 바로 앞 장이다 — 인물·공간·"
                        "시간대·조명이 뚝 끊기지 않게 참고한다. 이야기가 어디서 "
                        "시작해 어디서 끝나는지는 위 두 지점이 정한다.")
    people = "\n\n".join(b for b in (character_block(char, spec, cast, co, attached,
                                                     wear=scene.get("wear") if isinstance(scene.get("wear"), dict) else None),
                                     cast_sheet_block(list(cast_sheet_names)),
                                     fixed_block(fixed_names)) if b)
    return (text
            .replace("{{LANGUAGE_LINE}}", lang_mod.instruction(lang))
            .replace("{people}", people)
            .replace("{continuity}", con)
            .replace("{scene}", scene_instr))


def archive_page(run_dir: Path, page_no: int) -> Path | None:
    """지금 걸려 있는 장을 **지우기 전에** 지난 판으로 떠 둔다(#514).

    검수가 다시 그리라고 할 때마다 이전 그림을 지웠더니, 표지 1차 그림과 4쪽의
    원본·첫 다시 그림이 흔적 없이 사라졌다(2026-09-30, run 20260930T223006-456ff0).
    편집실의 다시 그리기(`RegenService.archive`)와 같은 자리·같은 이름
    (`pages/versions/pageNN.vK.png`)에 남겨서 편집실 지난 판 목록에 그대로 보인다.
    """
    src = page_path(run_dir, page_no)
    if not src.exists():
        return None
    vdir = run_dir / PAGE_DIR / "versions"
    vdir.mkdir(parents=True, exist_ok=True)
    have = [int(m.group(1)) for m in
            (re.fullmatch(rf"page{page_no:02d}\.v(\d+)\.png", f.name) for f in vdir.iterdir())
            if m]
    dst = vdir / f"page{page_no:02d}.v{max(have, default=0) + 1}.png"
    shutil.copy2(src, dst)
    log(f"  [지난 판] {src.name} -> versions/{dst.name}")
    return dst


def note_block(note: str) -> str:
    """편집실에서 사람이 적은 것 -> 그림 프롬프트 뒤에 붙는 문단.

    **연출을 지시로 바꾸지 않는다.** 사람이 "컷을 더 붙여라" 라고 적으면
    그건 따르되, 안 적은 것까지 이 문단 때문에 굳으면 안 된다 — 컷 대본
    단계를 없앤 이유가 그것이다. 그래서 적힌 것만 반영하라고 못 박는다.
    """
    return ("## 다시 그린다 — 이 장을 본 사람이 남긴 말\n\n"
            "이 장은 이미 한 번 그려졌고, 그것을 본 사람이 아래를 적었다. "
            "**같은 장면을 다시 그리되 아래를 반영한다.**\n\n"
            f"{note.strip()}\n\n"
            "- 위에 적힌 것만 바꾼다. 적히지 않은 것(컷 수·구도·카메라·여백·"
            "대사)은 **네가 그대로 다시 정한다** — 앞서 그린 것을 따라 할 "
            "필요도, 피할 필요도 없다.\n"
            "- 적힌 말이 이야기와 부딪히면 이야기를 따른다.\n")


def draw_continue(run_dir: Path, dry_run: bool = False, only=None,
                  allow_no_sheet: bool = False, on_page=None,
                  review: bool | None = None, note: str = "",
                  lang: str = "ko", cover_first: bool = False) -> list[dict]:
    """이어그리기 — **지금의 최종 방식.** 구체화(detail.json)·콘티(board.json)·
    컷 대본을 전부 건너뛰고, story 단계(방향 후보) 산출물만으로 그린다.

    표지가 1페이지, 씬이 2페이지부터다 — draw()·pageart.draw 와 같은 자리
    (`pages/pageNN.png`)에 쓴다. 씬 하나 = 이미지 하나로 고정한다(모델이
    알아서 이어 그리게 뒀던 첫 버전은 순서를 안 지키고 뒤 장면으로 건너뛰는
    문제가 실측으로 나왔다). 이어짐은 직전 그림을 참조로 붙이는 것과, 매
    호출에 전체 줄거리를 같이 주는 것 둘로만 잡는다 — 씬 사이 상태를 글로
    미리 요약해 두는 구체화 단계가 없다.

    on_page(meta) : 한 장이 끝날 때마다(성공이든 실패든) 바로 부른다 — 중간에
    죽어도 이미 나간 돈과, 실패였다면 그 사유까지 meta.json 에 남는다.
    검수 호출도 같은 자리로 넘긴다.

    review : 한 장을 그릴 때마다 **그린 것을 검수**한다(pagecheck). 직전 장과
    지금 장 두 그림을 이야기와 함께 모델에게 주고 "이어지는가" 를 묻는다.
    `이어짐` 이 아니거나 critical 이 나오면 그 장을 지우고 한 번 다시 그린다.
    None 이면 `.env`(`NH_PAGE_REVIEW`, 기본 켜짐)를 따른다.

    note : 편집실에서 사람이 적어 보낸 것(다시 그리기). 그리는 프롬프트
    **뒤**에 붙는다 — 모델은 뒤에 온 것을 더 세게 듣는다. 검수가 붙이는
    글(pagecheck.redraw_block)과 같은 자리이고, 둘 다 있으면 사람 말이 뒤에
    온다: 검수는 이야기가 어긋난 것을 잡는 장치이고, 사람은 그 판정까지
    보고 나서 다시 그리라고 한 것이라 사람 쪽이 더 최근이다.

    cover_first : 장면을 나누기 전에 표지만 먼저 그린다. 표지는 제목·소개·시트로 그리므로
    장면이 없어도 된다. scenes.json 이 없어도 멈추지 않고, only=[1] 과 함께 쓴다.

    검수를 그리기 **전**이 아니라 **후**에 두는 이유는, 컷을 미리 정해 주는
    순간 연출이 지시를 옮기기만 해서 평평해지기 때문이다 — 그래서 자유롭게
    그리게 두고, 나온 그림이 이야기와 어긋났을 때만 되돌린다.
    """
    pick = read_json(run_dir / "pick.json") or {}
    directions = read_json(run_dir / "directions.json") or []
    n = pick.get("n")
    direction = next((d for d in directions if d.get("n") == n), None) or (directions[0] if directions else {})
    # 완성본에서 고친 제목은 서버 DB 에만 있다. 다시 그리기가 넘긴 값이 파일의 처음 제목보다 먼저다.
    edited_title = (os.environ.get("NH_TITLE") or "").strip()
    if direction and edited_title:
        direction = {**direction, "title": edited_title}
    if not direction:
        raise SystemExit(f"{run_dir / 'directions.json'} 가 없습니다. 이야기 단계를 먼저 돌리세요.")

    # 장면 -- scene_prompt 가 고른 방향을 쪼개 만든 scenes.json 에서 읽는다
    # (직전 상태·끝나는 상태가 장면마다 이미 있다 — run.py --scenes 로 만든다).
    scene_data = read_json(run_dir / "scenes.json") or {}
    scenes = [s for s in (scene_data.get("scenes") or []) if isinstance(s, dict)]
    if not scenes and not cover_first:
        raise SystemExit(f"{run_dir / 'scenes.json'} 가 없습니다. "
                        "run.py --pick <번호> --scenes 를 먼저 돌리세요.")

    char = read_json(run_dir / "input.json")
    spec = read_json(run_dir / "sheet_spec.json")
    # cast — scene_prompt 가 장면을 쪼개면서 직접 뽑는다(scenes.json 의
    # "등장인물"). 옛 run(story_prompt 가 등장인물을 직접 뽑던 시절)을 위해
    # direction['cast']·board.json 도 순서대로 봐준다.
    cast = [c for c in (scene_data.get("cast") or [])
           if isinstance(c, dict) and (c.get("name") or "").strip()
           and not is_protagonist(char, c.get("name") or "")]
    if not cast:
        cast = [c for c in (direction.get("cast") or [])
               if isinstance(c, dict) and (c.get("name") or "").strip()
               and not is_protagonist(char, c.get("name") or "")]
    if not cast:
        board = read_json(run_dir / "board.json") or {}
        cast = [c for c in (board.get("cast") or [])
               if isinstance(c, dict) and (c.get("name") or "").strip()
               and not is_protagonist(char, c.get("name") or "")]

    sheet = run_dir / "sheet.png"
    if not sheet.exists() and not dry_run and not allow_no_sheet:
        raise SystemExit(
            f"캐릭터 시트가 없습니다: {sheet}\n"
            "        run.py --sheet 로 만들거나, 정말 없이 그리려면 --no-sheet 를 붙이세요.")
    # 함께 주인공인 사람의 시트 — sheets/<이름>.png. 한 명짜리면 [].
    co = co_sheets_of(run_dir, char)
    co_missing = [str(png) for _one, png, _spec in co if not png.exists()]
    if co_missing and not dry_run and not allow_no_sheet:
        raise SystemExit("함께 주인공인 사람의 시트가 없습니다: " + ", ".join(co_missing)
                         + "\n        run.py --sheet 로 만들거나, 정말 없이 그리려면 --no-sheet 를 붙이세요.")
    # 주인공 시트 — 번호 0 이 첫 주인공(sheet.png), 1 부터 함께 주인공. 장마다 sheet_plan 이 고른다.
    hero_sheets = [sheet] + [png for _one, png, _spec in co]
    co_people = [(one, spec_) for one, _png, spec_ in co]

    def sheet_refs(who: list[int]) -> list[Path]:
        return [hero_sheets[i] for i in who if i < len(hero_sheets) and hero_sheets[i].exists()]
    cast_sheets = cast_sheets_of(run_dir, char)    # 조연 시트(#548) — 없으면 빈 dict, 전과 같다
    if cast_sheets:
        log(f"[이어그리기] 조연 시트 {len(cast_sheets)}장: {', '.join(cast_sheets)}")

    # dry-run 은 키가 없어도 돌아야 한다 — backend_for() 는 키 없으면
    # SystemExit 이라, 진짜 생성일 때만 부른다.
    if dry_run:
        provider, model, quality = llm.provider_for(STAGE), "", ""
    else:
        provider, model, quality = imagegen.backend_for(STAGE)
    style = (llm.env("NH_STYLE") or llm.env("PAGE_STYLE") or imageprompt.DEFAULT_STYLE)
    dest = run_dir / PAGE_DIR
    dest.mkdir(parents=True, exist_ok=True)
    do_review = pagecheck.enabled() if review is None else bool(review)
    tries = pagecheck.max_redraw() if do_review else 0
    log(f"[이어그리기] 표지 1장 + 장면 {len(scenes)}개 · 그림체 {style} · {provider}"
        + (f":{model}" if model else "")
        + " · 이음새 있음(동시에 그려도 이어진다)"
        + (f" · 검수 켜짐(다시 그리기 {tries}회)" if do_review else " · 검수 꺼짐"))

    title, genre = direction.get("title") or "", direction.get("genre") or ""
    # 표지는 장면이 아니라 작품 소개로 그린다(build_cover_prompt). 소개가 없는
    # 옛 run 은 줄거리 요약으로 대신한다.
    intro = (direction.get("intro") or scene_data.get("plot")
             or direction.get("plot") or "").strip()
    fixed_names = [x for x in (scene_data.get("fixed") or []) if isinstance(x, str)]
    # 세계 재료(#502) — lore.json 이 있는 run 만. 없으면(옛 run) 프롬프트가 안 바뀐다.
    lore_world = lorebook.page_world(run_dir, int(n or 0)) if lorebook.enabled() and not (char or {}).get("lorebook") else ""

    made = []
    one = {}
    # 세계관 체험(input.json play=true)은 표지를 안 그린다(하은 2026-11-03) — 제목이 사건 그 자체라 표지가
    # 할 일이 없고 그림 값만 든다. 번호는 그대로(1 = 표지 자리)이고 1장을 건너뛴다. 체험이 아니면 예전과 같다.
    skip_cover = bool((char or {}).get("play"))
    if skip_cover and cover_first:
        log("[이어그리기] 세계관 체험 — 표지는 그리지 않습니다")
        return made
    for n_ in range(0, len(scenes) + 1):  # 0 = 표지, 1..len(scenes) = 씬
        page_no = n_ + 1
        if n_ == 0 and skip_cover:
            continue
        if n_ == 0:
            prompt = build_cover_prompt(title=title, genre=genre, intro=intro,
                                        char=char, spec=spec, cast=cast, style=style,
                                        fixed_names=fixed_names, lang=lang, co=co_people,
                                        attached=sheet_plan(char, None)[0])
        else:
            # 직전 그림이 **실제로 있는지**를 본다. 차례로 그릴 때는 늘 있지만,
            # 장면을 동시에 그리면 옆 장이 아직 안 끝나 없을 수 있다 — 그때
            # "첨부한 직전 그림" 이라고 적으면 없는 그림을 가리키게 된다.
            has_prev = page_path(run_dir, page_no - 1).exists()
            one = scenes[n_ - 1]
            lore = lorebook.page_block(lorebook.page_entries(
                lore_world, " ".join(str(one.get(k) or "") for k in ("where", "what", "acting", "prev", "ends"))
            )) if lore_world else ""
            who, room = sheet_plan(char, one)
            page_cast = cast_sheets_in_scene(cast_sheets, one, room)
            prompt = imageprompt.apply_style_sections(
                build_continue_prompt(direction, scenes, char, spec, cast,
                                      scene_no=n_, has_prev=has_prev, fixed_names=fixed_names,
                                      lang=lang, lore=lore, cast_sheet_names=page_cast, narration_none=bool(scene_data.get("narration_stage")), co=co_people, attached=who),
                style).replace("{style}", imageprompt.load_style(style))
        # 사람이 적어 보낸 것은 **맨 뒤**에 붙인다 — 모델은 뒤에 온 것을 더
        # 세게 듣는다. 그리라고 준 장면을 바꾸는 것이 아니라, 같은 장면을
        # 그 사람 말대로 다시 그리는 것이다.
        import userbook
        # 설정집 항목은 이 장의 장면 글로 고른다 — 그림체 설명까지 든 프롬프트 전체로 고르면 거의 모든 항목이 걸려
        # 그림 모델 한도(32,000자)를 넘겼다(2026-10-26, 마법학교 2화 2쪽 실패). 표지는 소개 글로.
        scene_text = intro if n_ == 0 else " ".join(str(one.get(k) or "") for k in ("where", "what", "acting", "look", "prev", "ends"))
        cont = (run_dir / "continuation.json").is_file()
        memory = ""
        if cont:
            import continuation
            memory = continuation.memory_block(run_dir)
        note_text = note_block(note) if note.strip() else ""
        # 키워드 항목은 한도 안에 남는 자리만큼만 고른다(돈 안 듦). 항상 참고 · 진행 상태는 늘 넣는다.
        room0 = IMAGE_PROMPT_MAX - len(prompt) - len(note_text) - len(memory) - 8
        fixed = userbook.block(char, scene_text, "image", cont, budget=0)          # 항상 참고 · 진행 상태만
        book = userbook.block(char, scene_text, "image", cont, budget=max(0, room0 - len(fixed)))
        extra = "\n\n".join(x for x in (book, memory) if x)
        base_prompt = prompt

        def assemble(more: str = "") -> str:
            """그림 모델에 보낼 글. 한도(32,000자)를 실제로 넘을 때만 설정집 · 연재 기억을 AI 로 한 번 줄인다
            (2026-10-26) — 그림체 · 인물 · 이 장면 지시 · 사람이 적은 말 · 검수 메모는 그대로 둔다. 안 넘으면 부르지 않는다."""
            nonlocal_extra = extra
            whole = base_prompt + ("\n\n" + nonlocal_extra if nonlocal_extra else "") + ("\n\n" + note_text if note_text else "") + ("\n\n" + more if more else "")
            if len(whole) <= IMAGE_PROMPT_MAX or not nonlocal_extra:
                return whole
            room = IMAGE_PROMPT_MAX - len(base_prompt) - len(note_text) - len(more) - 8
            short = fit_extra(nonlocal_extra, scene_text, room, run_dir, dry_run)
            return base_prompt + ("\n\n" + short if short else "") + ("\n\n" + note_text if note_text else "") + ("\n\n" + more if more else "")

        # 줄이기(AI 호출)는 이 프로세스가 실제로 그릴 장에만 — 장을 동시에 그리면 프로세스마다 이 반복문을 다 돌아서,
        # 모든 장을 줄이면 같은 호출이 장 수의 제곱만큼 나갔다(2026-10-26, 6장에 36번 · 947원).
        if only and page_no not in only:
            continue
        prompt = assemble()
        # 프롬프트는 **그릴 장의 것만 쓴다.** 장면을 동시에 그리면 프로세스마다
        # 이 반복문을 다 도는데, 자기가 안 그릴 장의 파일까지 쓰면 여럿이 같은
        # 파일에 동시에 써서 반 토막이 남는다.
        if only and page_no not in only:
            continue
        (dest / f"page{page_no:02d}.txt").write_text(prompt, encoding="utf-8")
        if dry_run:
            continue

        out = page_path(run_dir, page_no)
        label = "표지" if n_ == 0 else f"장면 {n_}/{len(scenes)}"
        if out.exists():
            log(f"  {label}: 이미 있습니다 (다시 그리려면 지우세요)")
            continue

        prev_img = page_path(run_dir, page_no - 1)
        # 참조 순서: 주인공 시트 → 이 장면의 조연 시트 → 직전 장. 표지(n_==0)에는 조연 시트를 안 붙인다.
        who, room = sheet_plan(char, scenes[n_ - 1] if n_ > 0 else None)
        page_refs = [cast_sheets[nm] for nm in (cast_sheets_in_scene(cast_sheets, scenes[n_ - 1], room) if n_ > 0 else [])]
        hero_refs = sheet_refs(who)
        wear_now = (scenes[n_ - 1].get("wear") if n_ > 0 else None) or {}
        if isinstance(wear_now, dict) and wear_now and not dry_run:
            names_all = [str((char or {}).get("name") or "")] + [str(o.get("name") or "") for o, _p, _s in co]
            hero_refs = [outfit_sheet(run_dir, names_all[i], str(wear_now.get(names_all[i]) or ""), hero_sheets[i], style, log)
                         if i < len(names_all) and str(wear_now.get(names_all[i]) or "").strip() else hero_sheets[i]
                         for i in who if i < len(hero_sheets) and hero_sheets[i].exists()]
        refs = hero_refs + page_refs + ([prev_img] if page_no > 1 and prev_img.exists() else [])
        layout = Path(llm.env("NH_LAYOUT_REF") or "")
        if str(layout) not in ("", ".") and layout.is_file():
            # 예전 판 구도로 다시 그리기(채팅 만화, 2026-11-19): 예전 판은 컷·구도가 좋고 새 시트는 얼굴이 좋을 때.
            # 직전 장은 빼고 붙인다 — 직전 장이 예전 얼굴이면 그 얼굴이 옮아온다. 이어짐은 밑그림과 장면 글이 맡는다
            refs = [r for r in refs if r != prev_img] + [layout]
            prompt += ("\n\n## 예전 판 밑그림 — 구도만 이 그림 그대로 (마지막에 첨부한 흐린 흑백 그림)\n"
                       "마지막에 첨부한 흐린 흑백 그림은 이 장을 예전에 그린 판을 뭉개 놓은 밑그림이다. 여기서는 컷 나누기와 컷 크기, 카메라 각도, "
                       "인물의 자리·자세·포즈·몸이 닿은 모양, 말풍선 자리만 가져온다. 이 밑그림은 흐려서 얼굴·머리·옷이 보이지 않는다 — "
                       "인물의 얼굴 생김새·앞머리·머리카락·눈매·옷·문신은 전부 앞에 붙인 캐릭터 시트와 옷차림 칸대로 새로 그린다. "
                       "밑그림에 보이는 머리 윤곽(가르마·머리 길이·흐르는 방향)도 따르지 않는다 — 앞머리와 얼굴에 흘러내린 머리칼, 눈 모양은 시트 그대로다. "
                       "색과 선도 밑그림이 아니라 시트의 그림체로 완성한다.")
        style_ref = Path(llm.env("NH_STYLE_REF") or "")
        if str(style_ref) not in ("", ".") and style_ref.is_file() and style_ref.resolve() != out.resolve():
            # 그림체·색감 기준 장(채팅 만화, 2026-11-19): 장마다 따로 그리면 색감·선이 왔다갔다 해서, 사람이 고른 한 장에 맞춘다.
            refs = refs + [style_ref]
            prompt += ("\n\n## 그림체·색감 기준 장 (맨 마지막에 첨부한 완성된 장)\n"
                       "맨 마지막에 첨부한 장은 이 작품에서 사람이 고른 기준 장이다. 선의 굵기와 질감, 채색 방식, 명암 넣는 법, 피부 톤, "
                       "전체 색감(따뜻한 분홍빛이 도는 정도·채도·밝기)을 이 장과 똑같이 맞춘다. 이 장의 구도·컷·인물 자리·대사는 따르지 않는다 — "
                       "그것은 위의 장면 글과 밑그림을 따른다. 얼굴은 캐릭터 시트대로 그린다.")
        log(f"[{label}] 참조 {len(refs)}장 …")
        meta = None
        for attempt in (1, 2):
            try:
                meta = imagegen.paint(STAGE, prompt, out, refs=refs, kind=imagegen.PAGE_KIND)
                break
            except BaseException as exc:                             # noqa: BLE001
                # 실패해도 무엇에 얼마나 썼는지는 남겨야 나중에 비용을 정산할 수
                # 있다 — 성공 때와 같은 모양(stage·provider·model·cost)에 error 만
                # 더해서 on_page 로 넘긴다. 이어그리기는 직전 이미지가 있어야
                # 다음 장을 그릴 수 있으므로, 실패하면 여기서 멈춘다.
                err_meta = {"stage": STAGE, "provider": provider, "model": model,
                           "quality": quality, "page": page_no, "scene": n_,
                           "refs": [r.name for r in refs],
                           "cost": {"input": 0.0, "output": 0.0, "cache_read": 0.0,
                                    "cache_write": 0.0, "total": 0.0},
                           "error": f"{type(exc).__name__}: {exc}",
                           "output_path": str(out)}
                if on_page:
                    on_page(err_meta)
                log(f"  실패 [{label}]: {err_meta['error']}")
                cats = failure.refusal_categories(exc)
                if cats is not None and attempt == 1:
                    # 안전 검사는 한 번은 스스로 다시 그린다(#531) — 걸린 분류를 알려 주고.
                    log(f"  [{label}] 안전 검사({', '.join(cats) or '분류 미상'}) — 한 번 다시 그립니다")
                    prompt = prompt + "\n\n" + failure.safety_note(cats)
                    continue
                if cats is not None:
                    failure.write(run_dir, STAGE, "image_safety", err_meta["error"], cats)
                    # **장마다 따로 남긴다(#626).** 여러 장을 동시에 그리면 failure.json 하나를 서로 덮어써서,
                    # 서버가 어느 장이 왜 실패했는지 못 가렸다. 서버는 이 표시가 있는 장만 「안전 기준에 걸려
                    # 빠진 장」으로 보고, 한두 장이면 나머지를 살려 완성한다.
                    failure.write_page(run_dir, page_no, err_meta["error"], cats)
                    raise SystemExit(f"{label}이 두 번 연속 안전 검사에 걸렸습니다({', '.join(cats)})") from exc
                failure.write(run_dir, STAGE, "error", err_meta["error"])
                raise
        meta["page"] = page_no
        meta["scene"] = n_
        failure.clear_page(run_dir, page_no)     # 걸렸던 장을 다시 그려 냈다 — 빠진 장이 아니다(#626)
        made.append(meta)
        if on_page:
            on_page(meta)
        log(f"  -> {out}  (${meta['cost'].get('total', 0):.4f})")

        if not do_review:
            continue
        # 표지는 이야기의 한 순간이 아니라 "이어지는가" 를 볼 것이 없다. 대신
        # 표지 모양인가(칸 하나 · 말풍선 없음 · 제목 그대로)를 본다(covercheck).
        if n_ == 0:
            for attempt in range(tries + 1):
                got, rmeta = covercheck.review_cover(
                    run_dir, title, suffix="" if attempt == 0 else f".{attempt + 1}")
                if rmeta and on_page:
                    on_page(rmeta)
                if not got or got["verdict"] == "통과":
                    break
                if attempt >= tries:
                    log("  [표지 검수] 다시 그릴 횟수를 다 썼습니다 — 표지는 그대로 둡니다")
                    break
                log(f"  [표지 검수] 다시 그립니다 ({attempt + 1}/{tries})")
                archive_page(run_dir, page_no)
                out.unlink(missing_ok=True)
                again = assemble(covercheck.redraw_block(got))
                (dest / f"page01.redraw{attempt + 1}.txt").write_text(again, encoding="utf-8")
                try:
                    meta = imagegen.paint(STAGE, again, out, refs=refs,
                                          kind=imagegen.PAGE_KIND)
                except BaseException as exc:                             # noqa: BLE001
                    err_meta = {"stage": STAGE, "provider": provider, "model": model,
                               "quality": quality, "page": page_no, "scene": 0,
                               "redraw": attempt + 1,
                               "refs": [r.name for r in refs],
                               "cost": {"input": 0.0, "output": 0.0, "cache_read": 0.0,
                                        "cache_write": 0.0, "total": 0.0},
                               "error": f"{type(exc).__name__}: {exc}",
                               "output_path": str(out)}
                    if on_page:
                        on_page(err_meta)
                    log(f"  실패 [표지 다시 그리기]: {err_meta['error']}")
                    cats = failure.refusal_categories(exc)
                    failure.write(run_dir, STAGE, "error" if cats is None else "image_safety",
                                  err_meta["error"], cats)
                    raise
                meta["page"], meta["scene"], meta["redraw"] = page_no, 0, attempt + 1
                made.append(meta)
                if on_page:
                    on_page(meta)
                log(f"  -> {out}  (${meta['cost'].get('total', 0):.4f})")
            continue
        # 검수에게 "앞 장이 어디까지 갔는지" 를 알려 주는 자리. scenes.json 에
        # 이미 정해져 있는 값이라, 앞 장 검수를 기다리지 않아도 되고 장면을
        # 동시에 그려도 검수가 같은 기준으로 본다.
        prev_from, last = opens_at(scenes, n_), None
        for attempt in range(tries + 1):
            got, rmeta = pagecheck.review_page(
                run_dir, page_no, scene_no=n_, direction=direction,
                char=char, cast=cast, prev_is_cover=(n_ == 1),
                next_from=prev_from,
                suffix="" if attempt == 0 else f".{attempt + 1}",
                # 그림이 보고 그린 것과 **같은 장면**을 검수에게 준다.
                # direction 만 넘기던 때는 검수 쪽 장면 목록이 통째로
                # 비었다(pagecheck.scene_texts 참고).
                scenes=scenes)
            if rmeta and on_page:
                on_page(rmeta)
            if not got:
                # 검수를 못 했다. 그림은 이미 값을 치렀으니 그대로 둔다 —
                # 판정이 없는 것을 통과로 여겨 다음 장으로 넘어간다.
                break
            last = got
            if got["verdict"] == "통과":
                break
            if attempt >= tries:
                log(f"  [검수] 다시 그릴 횟수를 다 썼습니다 — 이 장은 그대로 둡니다")
                break
            log(f"  [검수] 다시 그립니다 ({attempt + 1}/{tries})")
            archive_page(run_dir, page_no)
            out.unlink(missing_ok=True)
            again = assemble(pagecheck.redraw_block(got))
            (dest / f"page{page_no:02d}.redraw{attempt + 1}.txt").write_text(
                again, encoding="utf-8")
            try:
                meta = imagegen.paint(STAGE, again, out, refs=refs,
                                      kind=imagegen.PAGE_KIND)
            except BaseException as exc:                                 # noqa: BLE001
                err_meta = {"stage": STAGE, "provider": provider, "model": model,
                           "quality": quality, "page": page_no, "scene": n_,
                           "redraw": attempt + 1,
                           "refs": [r.name for r in refs],
                           "cost": {"input": 0.0, "output": 0.0, "cache_read": 0.0,
                                    "cache_write": 0.0, "total": 0.0},
                           "error": f"{type(exc).__name__}: {exc}",
                           "output_path": str(out)}
                if on_page:
                    on_page(err_meta)
                log(f"  실패 [{label} 다시 그리기]: {err_meta['error']}")
                cats = failure.refusal_categories(exc)
                failure.write(run_dir, STAGE, "error" if cats is None else "image_safety",
                              err_meta["error"], cats)
                raise
            meta["page"], meta["scene"], meta["redraw"] = page_no, n_, attempt + 1
            made.append(meta)
            if on_page:
                on_page(meta)
            log(f"  -> {out}  (${meta['cost'].get('total', 0):.4f})")

    if dry_run:
        log(f"[이어그리기] 프롬프트만 썼습니다 -> {dest}")
    elif made:
        total = sum(m["cost"].get("total", 0) for m in made)
        log(f"끝났습니다 — {len(made)}장 · ${total:.4f} -> {dest}")
    return made


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--run-id", required=True, help="detail.json 이 있는 run")
    p.add_argument("--only", type=int, nargs="*", default=[],
                   help="이 페이지 번호만 (1 이 표지)")
    p.add_argument("--dry-run", action="store_true", help="프롬프트만 쓰고 호출하지 않는다")
    p.add_argument("--no-sheet", action="store_true",
                   help="캐릭터 시트 없이 진행 (인물이 장면마다 달라진다)")
    p.add_argument("--no-review", action="store_true",
                   help="그린 뒤 검수를 하지 않는다 (기본은 켜짐 — .env 의 "
                        "NH_PAGE_REVIEW=0 과 같다)")
    args = p.parse_args(argv)
    # on_page 를 안 넘기면 이 스크립트로 그린 판은 meta.json 에 한 줄도 안
    # 남는다 — 실제로 그렇게 그려져 png 만 있고 비용 기록이 통째로 빠진 run
    # 이 있다(20260831T121734-c17371 · 20260831T194100-c6c00b). 같은 그림을
    # 어느 명령으로 그렸느냐에 따라 정산이 달라지면 안 된다.
    run_dir = RUNS_DIR / args.run_id
    draw_continue(run_dir, dry_run=args.dry_run, only=args.only or None,
                 allow_no_sheet=args.no_sheet,
                 review=False if args.no_review else None,
                 on_page=lambda meta: record(run_dir, meta))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
