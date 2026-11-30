# 캐치피싱 서버 입구 (Vercel이 이 파일의 app을 실행함)
# 서버 약속 (docs/설계_A_흐름과_서버약속.md):
#   1 /api/start   2 /api/answer   3 /api/result   4 /api/check-url
# 5(관리자 통계)는 겉모양과 주소만 먼저 만들어 둠. 통계 계산은 C의 stats.py가 오면 채운다.
# 6(기록 검사): C의 ledger_v2.verify_ledger로 장부 전체와 마지막 기록 표시(head)를 검사한다 (A 10/28 연결, 10/30 v2).
# 8(연쇄형 단계): /api/chain. 연쇄형 카드의 2·3단계 행동을 받아 다음 단계나 해설을 돌려주고, 끝나면 장부에 한 줄 저장 (A 10/29).
# 9(연쇄형 연습): /api/practice. 사전과 사후 사이 연습 카드를 준다 (A 11/19). 1번은 mode(personal/org)를 보내면 새 흐름(세트 A·B, 사후는 반대 세트)
# 10(자유 훈련 기록): /api/train-log. 한 판 끝난 숫자를 장부와 다른 표에 남긴다 (A 11/20)
# 11(순위표): /api/rank. GET은 위 10명, POST는 누른 기록과 별명을 받아 서버가 점수를 다시 계산해 올린다 (A 11/24)
# 12(게임 시작표): /api/train-start. 서버가 서명한 시작표를 준다. 순위표에 낼 때 필요 (A 11/24)
# 13(제작팀 기록): /api/rank/team. 회사 코드가 맞으면 이번 판(서버가 다시 계산한 점수)을 제작팀 기록으로 올린다 (A 11/25)
# 7(장부 기록): 2번(/api/answer)에서 채점이 끝나면 C의 ledger_v2.append_record로 장부에 한 줄 저장한다 (A 10/28, 10/30 v2).
# 결과(3번)는 지금처럼 화면이 보낸 선택 목록으로 서버가 다시 채점한다 (팀 결정 10/28).

import hmac
import json
import os
import random
import re
import secrets
import sys
import time

from flask import Flask, jsonify, request, send_from_directory

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "backend", "url_analyzer"))
sys.path.insert(0, os.path.join(ROOT, "backend", "email_analyzer"))

from url_analyzer import analyze_url  # noqa: E402
from email_analyzer import analyze_email, build_raw, URGENT_WORDS  # noqa: E402

# 장부(DB) 저장 코드 (C의 ledger_v2.py, hashchain_v2.py, 10/30 바꿔 끼움)
# 하는 일: db_logs 폴더의 장부 코드를 불러온다
# 이유: 게임 기록을 해시체인 장부에 남기려고 (서버 약속 7번). v2는 비밀 열쇠(HMAC, 환경 변수 HASH_SECRET)와 끝 기록 삭제 감지(ledger_head 표)를 더했다
# 참고: 불러오기에 실패해도 게임은 그대로 돌아가게 try로 감쌌다 (팀 결정: 장부 저장이 실패해도 게임은 계속).
#       v2가 실패해도 예전 ledger.py로 돌아가지 않는다. 지문 계산 방식이 달라 장부가 섞이기 때문
sys.path.insert(0, os.path.join(ROOT, "backend", "db_logs"))
try:
    from ledger_v2 import append_record, load_entries, verify_ledger  # noqa: E402
    LEDGER_READY = True
except Exception as e:  # noqa: BLE001
    print("장부 코드 불러오기 실패:", type(e).__name__)
    LEDGER_READY = False
# 자유 훈련 게임 기록 (A 11/20): 장부와 다른 표(game_logs). 불러오기에 실패해도 게임은 그대로 돈다
try:
    from game_log import append_game, load_games  # noqa: E402
    GAMELOG_READY = True
except Exception as e:  # noqa: BLE001
    print("게임 기록 불러오기 실패:", type(e).__name__)
    GAMELOG_READY = False


# 맞춤 피드백 코드 (C의 feedback.py)
# 하는 일: 결과 화면 "이렇게 해 보세요" 문장을 고른다. 불러오기에 실패하면 아래 CASE_TIPS(임시)로 그대로 동작한다
try:
    from feedback import make_tips  # noqa: E402
except Exception as e:  # noqa: BLE001
    print("feedback 불러오기 실패:", type(e).__name__)
    make_tips = None

# 자유 훈련 순위표 (A 11/24): 불러오기에 실패하면 순위표만 "준비 중"으로 보이고 게임은 그대로 돈다
try:
    from rank import submit as rank_submit, top as rank_top, nick_of, other_nicks, claim_token, get_team, set_team  # noqa: E402
    RANK_READY = True
except Exception as e:  # noqa: BLE001
    print("순위표 코드 불러오기 실패:", type(e).__name__)
    RANK_READY = False

# 관리자 틀린 시도 막기 (A 11/24, 작품 보안 점검): 불러오기에 실패해도 회사 코드 검사는 그대로 한다
try:
    from admin_guard import locked_seconds, record_fail, record_success  # noqa: E402
    GUARD_READY = True
except Exception as e:  # noqa: BLE001
    print("관리자 막기 코드 불러오기 실패:", type(e).__name__)
    GUARD_READY = False

# 관리자 통계 계산 코드 (C의 stats.py)
# 하는 일: 장부 기록 목록을 관리자 화면용 숫자로 바꾸는 compute_stats를 불러온다
# 이유: 서버 약속 5번 (/api/admin/stats)
# 참고: 장부 코드와 따로 감쌌다. 통계 코드에 문제가 생겨도 게임 기록 저장과 기록 검사는 그대로 돌아간다
try:
    from stats import compute_stats  # noqa: E402
    STATS_READY = True
except Exception as e:  # noqa: BLE001
    print("통계 코드 불러오기 실패:", type(e).__name__)
    STATS_READY = False


app = Flask(__name__)
FRONTEND = os.path.join(ROOT, "frontend")

# 팀 결정 (인수인계서 6-1)
JOBS = {"hr", "finance", "sales", "dev", "office"}
CHOICES = {"click", "call", "official"}
CASE_NAMES = {"A": "기관 사칭", "B": "도메인 위조", "C": "심리 압박", "D": "연쇄형 공격"}
# 맞춤 피드백 문장 (임시. C가 정할 규칙으로 바꿀 자리)
CASE_TIPS = {
    "A": "기관이나 회사 이름이 보여도 믿기 전에, 그 기관의 대표번호나 공식 앱으로 직접 확인하세요.",
    "B": "주소를 한 글자씩 읽어 보세요. 진짜 이름과 한 글자만 달라도 가짜일 수 있어요.",
    "C": "\"오늘 중\", \"불이익\" 같은 말로 서두르게 하면 잠깐 멈추는 것부터 시작하세요.",
    "D": "앱 설치나 추가 입력을 요구하면 첫 단계에서 멈추세요. 한 번 누르면 다음 함정으로 이어져요.",
}

# 시나리오 카드 읽기 (B가 쓴 파일, 정답 포함이라 서버만 읽음)
with open(os.path.join(ROOT, "scenarios", "scenarios.json"), encoding="utf-8") as f:
    SCENARIOS = {s["scenario_id"]: s for s in json.load(f)["scenarios"]}

# 참고: choice_labels는 시나리오마다 다른 선택지 문구 (B가 scenarios.json에 추가, A 11/02). 채점 키(click·call·official)는 그대로
PUBLIC_FIELDS = ["scenario_id", "channel", "sender", "subject", "body", "link", "attachment", "choice_labels", "from", "reply_to"]
# 수정 (A 11/19): from·reply_to 추가. 새 카드는 sender에 이름만 있어서, 메일 화면에서 이름을 누르면 보낸 주소와 답장 주소가 보이게 하려고 (B 11/16 부탁).
#   실제 메일 앱에서도 보이는 값이라 정답을 흘리지 않는다. 인증 결과(auth_results)는 엔진 분석용이라 보내지 않는다

# 개인용·기관용 체험 (A 11/19, 흐름 문서 6번 "서버", 팀 결정 3·8·15번)
MODES = {"personal", "org"}
TARGETS = {"personal": {"student", "general"}, "org": {"worker"}}   # 장부 target 칸 (칸 이름 사전)
SETS = ("A", "B")
# 기관 코드 (A 11/20, 교수님 피드백 "기관별 성취도"): 기관용 체험 첫 화면에서 받고 장부에 org_code로 남긴다
# 참고: 비밀 값이 아니라 기관을 묶는 이름표다 (관리자 화면은 회사 코드로 들어가서 겹치지 않음). 코드가 없는 사람은 DEMO
ORG_CODES = {"DEMO": "체험용 (코드 없음)", "ORG1": "시연 기관 1", "ORG2": "시연 기관 2"}
# 3차 시범 운영 기간 (A 11/22): 한국 11/21 0시 ~ 11/22 19시 = 세계 표준시 11/20 15:00 ~ 11/22 10:00. 장부 시각은 세계 표준시
TRIAL_START, TRIAL_END = "2026-11-20T15:00:00", "2026-11-22T10:00:00"


def pick_scenarios(job):
    # 하는 일: 공통 카드(job_group이 common)와 내 직군 카드만 골라 순서를 섞는다 (팀 결정: 공통 4 + 직군 1 = 5개)
    # 이유: 직군에 맞는 문제를 풀게 하고, 정상 메시지가 늘 같은 자리에 나와 위치를 외우는 일을 막으려고
    # 참고: 정답·채점은 scenario_id로 찾기 때문에 순서를 섞어도 채점에는 영향이 없다
    # 수정 (A 11/19): 새 카드(개인용, 세트 B 직군 카드, 연쇄형 연습)는 예전 화면에 섞이지 않게 뺀다.
    #   새 화면으로 바꾸기 전까지 예전 화면도 그대로 돌아가게 하려고. 예전 화면은 공통 3 + 직군 1 = 4개가 나온다
    cards = [s for s in SCENARIOS.values() if s.get("job_group") in ("common", job)
             and s.get("audience") != "personal" and s.get("set") != "B" and not s.get("practice")]
    random.shuffle(cards)
    return cards


def pick_set(mode, set_name, job=None):
    # 하는 일: 개인용·기관용 세트 하나(4문제)를 골라 순서를 섞는다 (A 11/19)
    # 이유: 팀 결정 3번. 사전과 사후는 쌍둥이 세트 A·B. 기관용은 공통 3 + 내 직군 카드 1 (직군 카드는 pair 4번)
    # 참고: 카드는 이름표 audience·set·pair로 고른다 (B 11/16). 연쇄형 연습 카드(practice)는 여기서 나오지 않는다
    cards = [s for s in SCENARIOS.values()
             if s.get("audience") == mode and s.get("set") == set_name and not s.get("practice")]
    if mode == "org":
        cards = [s for s in cards if s.get("pair") != 4 or s.get("job_group") == job]
    random.shuffle(cards)
    return cards


def pre_set_of(answers, mode):
    # 하는 일: 사전 체험에서 푼 카드 번호로 그 사람이 본 세트(A/B)를 알아낸다 (A 11/19)
    # 이유: 사후는 반대 세트를 내야 한다. 화면이 보낸 "세트" 글자를 믿지 않고, 실제로 푼 카드에서 서버가 직접 확인한다
    # 참고: 카드가 하나도 없거나, 다른 체험(개인용·기관용)이나 두 세트가 섞여 있으면 None
    sets = set()
    for a in answers:
        card = SCENARIOS.get(a.get("scenario_id")) if isinstance(a, dict) else None
        if card is None or card.get("audience") != mode or card.get("set") not in SETS:
            return None
        sets.add(card["set"])
    return sets.pop() if len(sets) == 1 else None


def pick_retry(first_answers):
    # 하는 일: 다시 도전(2회차) 문제를 고른다. 1회차에 안 본 피싱 3개(1회차에 속은 유형부터) + 정상 2개 (A 11/02)
    # 이유: 같은 문제를 다시 내면 외워서 맞힐 수 있다. 처음 보는 문제에서도 막아야 "판단하는 법을 배웠다"고 말할 수 있다.
    #       약한 유형을 다시 연습하게 하려고 1회차에 속은 유형을 먼저 낸다
    # 참고: 1회차 답은 화면이 보낸 목록을 서버가 다시 채점해 속은 유형을 찾는다 (결과 3번과 같은 방식). 정상 카드는 2개뿐이라 다시 나온다
    seen, missed = set(), set()
    for a in first_answers:
        card = SCENARIOS.get(a.get("scenario_id")) if isinstance(a, dict) else None
        if card is None or a.get("choice") not in CHOICES:
            continue
        seen.add(card["scenario_id"])
        if not grade(card, a["choice"])[0]:
            missed.update(t for t in (card.get("case_type") or "").split("+") if t)
    # 수정 (A 11/03): 2회차 전용 카드(job_group "retry", B 11/03 S10~S12)가 3개 이상이면 그것만 쓴다.
    #   1회차(공통 2 + 직군 1)와 유형이 짝이 되게 만든 카드라 공정하게 비교된다. 모자라면 예전처럼 안 본 피싱에서 고른다
    retry_cards = [s for s in SCENARIOS.values() if s.get("job_group") == "retry" and s.get("is_phishing")]
    if len(retry_cards) >= 3:
        # 수정 (A 11/03): 정상도 2회차 전용(S13·S14)이 있으면 그것을 쓴다. 1회차 정상(S05·S08)은 해설로 답을 봐서 비교가 공정하지 않기 때문
        normal = [s for s in SCENARIOS.values() if not s.get("is_phishing") and s.get("job_group") == "retry"][:2]
        if len(normal) < 2:
            normal = [s for s in SCENARIOS.values() if not s.get("is_phishing") and s.get("job_group") != "retry"][:2]
        cards = retry_cards[:3] + normal
        random.shuffle(cards)
        return cards
    pool = [s for s in SCENARIOS.values() if s.get("is_phishing") and s["scenario_id"] not in seen and s.get("job_group") != "retry"]
    random.shuffle(pool)
    pool.sort(key=lambda s: 0 if missed & set((s.get("case_type") or "").split("+")) else 1)
    phish = pool[:3]
    if len(phish) < 3:   # 안 본 피싱이 모자라면 본 피싱으로 채운다 (시나리오 9개 기준으로는 생기지 않음)
        rest = [s for s in SCENARIOS.values() if s.get("is_phishing") and s not in phish]
        random.shuffle(rest)
        phish += rest[:3 - len(phish)]
    normal = [s for s in SCENARIOS.values() if not s.get("is_phishing")][:2]
    cards = phish + normal
    random.shuffle(cards)
    return cards


def grade(card, choice):
    # 채점 규칙 (팀 결정): 피싱이면 official만 정답, 정상이면 모두 정답이고 official은 과잉 의심
    if card["is_phishing"]:
        return choice == "official", False
    return True, choice == "official"


def analyze_card(card):
    # 이메일 카드는 이메일 탐지 엔진, 링크가 있는 문자 카드는 링크 탐지 엔진으로 분석
    if card.get("channel") == "email":
        try:
            return analyze_email(build_raw(card), f"{card['scenario_id']}.eml", card.get("attachment"))
        except Exception:
            return None
    if card.get("link"):
        try:
            return analyze_url(card["link"])
        except Exception:
            return None
    return None


ANON_ID = re.compile(r"^U[0-9A-F]{6}$")  # /api/start가 만드는 익명 번호 모양
SURVEY_KEYS = ("Q1", "Q2", "Q3", "Q4")


def save_to_ledger(data, card, choice, ok, over, analysis, stopped_step=None):
    # 하는 일: 장부 한 줄(10칸, 설계 A "장부 한 줄에 넣을 것")을 만들어 C의 append_record로 저장한다
    # 이유: 서버 약속 7번. 관리자 통계와 기록 검사가 이 장부를 쓴다
    # 참고: 화면이 직군·문진표를 안 보내면(옛 화면) 저장하지 않고 넘어간다. 저장이 실패해도 게임은 계속하고 서버 로그에만 남긴다
    if not LEDGER_READY:
        return False
    anon, job, sc = data.get("anon_id"), data.get("job"), data.get("self_check")
    mode = data.get("mode")
    # 수정 (A 11/19): 새 화면(mode를 보냄)은 개인용이면 직군 없이 저장한다. 예전 화면은 지금처럼 직군이 있어야 저장
    if mode in MODES:
        if mode == "personal":
            job = None
        if mode == "org" and (job not in JOBS or data.get("org_code") not in ORG_CODES):
            return False
        if card.get("audience") not in (None, mode):   # 개인용 체험에 기관용 카드를 보낸 경우 등
            return False
        if data.get("target") not in TARGETS[mode] or not isinstance(data.get("revisit"), bool):
            return False
    elif mode is not None or job not in JOBS:
        return False
    if not (isinstance(anon, str) and ANON_ID.match(anon) and isinstance(sc, dict)):
        return False
    # 하는 일: 문진표는 Q1~Q4만, 짧은 값만 남긴다 / 이유: 정해진 값만 받는다는 보안 원칙
    self_check = {k: sc[k] for k in SURVEY_KEYS if isinstance(sc.get(k), (int, str)) and len(str(sc[k])) <= 60}
    record = {
        "anon_id": anon, "job": job, "self_check": self_check,
        "scenario_id": card["scenario_id"], "case_type": card.get("case_type"),
        "is_phishing": card["is_phishing"], "choice": choice,
        "is_correct": ok, "over_suspicion": over, "analysis": analysis,
    }
    # 하는 일: 연쇄형 카드면 몇 단계에서 멈췄는지(stopped_step)를 함께 남긴다 (A 10/29 결정)
    # 참고: 연쇄형이 아닌 카드 기록에는 이 칸을 넣지 않는다. 값 1·2·3 = 그 단계에서 멈춤, 0 = 멈추지 못함 (choice로 click·call 구분)
    if stopped_step is not None:
        record["stopped_step"] = stopped_step
    # 하는 일: 다시 도전(2회차) 기록이면 round: 2를 남긴다. 1회차 기록은 지금 모양 그대로 (A 11/02)
    # 이유: 관리자 화면에서 같은 사람의 1회차와 2회차를 비교하고, 기존 통계는 1회차만으로 계산하려고
    if data.get("round") == 2:
        record["round"] = 2
    # 하는 일: 새 칸 (11/13 이름 정함, 칸 이름 사전). 새 화면 기록에만 넣고, 예전 화면 기록은 지금 모양 그대로 (A 11/19)
    # 이유: 관리자 통계에서 개인용·기관용, 세트, 대상, 해 본 적 있는지별로 나누고, 연쇄형 연습은 비교 통계에서 빼려고 (팀 결정 15번)
    # 참고: set과 practice는 화면이 보낸 값이 아니라 카드 파일에서 꺼낸다 (화면이 바꿔 보낼 수 없게)
    if mode in MODES:
        record["mode"] = mode
        record["target"] = data["target"]
        record["revisit"] = data["revisit"]
        if mode == "org":
            record["org_code"] = data["org_code"]
        # 하는 일: 같은 기기(브라우저)에서 체험을 이미 끝까지 한 적이 있으면 표시 (A 11/20)
        # 이유: "체험은 한 번만"이라고 해도 2차 때 여러 번 한 사람이 여러 명으로 세어졌다. 본인 답(revisit)과 따로 남겨서 걸러 본다
        # 참고: 이름 같은 개인정보가 아니라 그 브라우저에 남긴 "완료" 표시만 본다. 다른 기기·시크릿 창은 못 알아챈다
        if data.get("device_repeat") is True:
            record["device_repeat"] = True
        if card.get("set") in SETS:
            record["set"] = card["set"]
        if card.get("practice"):
            record["practice"] = True
        # 하는 일: 문제가 뜬 뒤 고르기까지 걸린 초 (소수 한 자리). 감점에는 쓰지 않고 통계용으로만 남긴다 (A 11/20)
        # 참고: 화면이 재서 보내는 값이라 0~600초 숫자만 받는다. 시간 안에 골랐는지는 LIMIT(문자 15초, 메일 25초)와 비교해 계산
        sec = data.get("answer_sec")
        if isinstance(sec, (int, float)) and not isinstance(sec, bool) and 0 <= sec <= 600:
            record["answer_sec"] = round(float(sec), 1)
    try:
        append_record(record)
        return True
    except Exception as e:  # noqa: BLE001
        # 참고: DB 주소가 로그에 남지 않게 오류 종류와 앞부분만 적는다
        print("장부 저장 실패:", type(e).__name__, str(e)[:120])
        return False


def bad(msg):
    return jsonify({"error": msg}), 400


CHAIN_PUBLIC = ["title", "body", "continue_label", "stop_label"]  # 단계 화면에 보여 줄 칸 (해설은 끝날 때만)


def chain_step(card, step):
    # 하는 일: 연쇄형 카드의 step단계(2부터) 화면 내용을 해설 없이 돌려준다
    # 이유: 정답·해설은 미리 보내지 않는다는 보안 원칙. 단계 해설은 체험이 끝날 때 서버가 보낸다
    info = card["chain"][step - 2]
    return {"scenario_id": card["scenario_id"], "step": step, **{k: info.get(k) for k in CHAIN_PUBLIC}}


def short_line(card, explanation):
    # 하는 일: 해설 화면 맨 위에 보일 요점 한 줄을 고른다 (A 11/02)
    # 이유: 참여자 의견 "해설 글이 많다". 요점을 먼저 보여 주고 긴 해설은 [자세히 보기] 안에 넣으려고
    # 참고: B가 쓴 explanation_short를 쓴다. 없거나, 연쇄형처럼 해설이 단계마다 바뀌면 해설의 첫 문장을 쓴다
    if card.get("explanation_short") and explanation == card.get("explanation"):
        return card["explanation_short"]
    m = re.match(r"(.+?[.!?])(\s|$)", explanation or "")
    return m.group(1) if m else (explanation or "")


def final_answer(card, ok, over, analysis, explanation, logged, stopped_step=None):
    # 하는 일: 해설 화면에 필요한 답을 한 모양으로 만든다 (2번 answer와 연쇄형 chain이 함께 씀)
    text_clues = [w for w in URGENT_WORDS if w in (card.get("body") or "")] if card.get("channel") == "sms" else []
    out = {
        "is_correct": ok,
        "over_suspicion": over,
        "is_phishing": card["is_phishing"],
        "analysis": analysis,
        "clues": card["clues"],
        "explanation": explanation,
        "explanation_short": short_line(card, explanation),
        # 참고: 연쇄형이면 단계 화면 제목들 (해설·결과에 "문자 → 단계1 → 단계2"로 보여 줌, A 11/03). 답한 뒤라 보내도 된다
        "chain_titles": [c.get("title") for c in card.get("chain") or []],
        # 참고: consequence는 "실제였다면 일어났을 피해" 문구 (선택, B가 시나리오마다 쓸 수 있음, A 11/02).
        #       정답을 알려 주는 셈이라 문제를 낼 때는 보내지 않고 답한 뒤에만 보낸다. 없으면 화면이 행동에 맞는 기본 문구를 쓴다
        "consequence": card.get("consequence"),
        "logged": logged,  # 장부에 저장됐는지 (확인용)
        "text_clues": text_clues,  # 문자 본문에서 찾은 압박 문구 (점수와 별도)
    }
    if stopped_step is not None:
        out["stopped_step"] = stopped_step
    return out


@app.get("/")
def home():
    # 첫 화면: 체험 시작 / 링크 바로 검사 (설계 A 화면 순서)
    return send_from_directory(FRONTEND, "home.html")


@app.get("/check")
def check_page():
    # 링크 직접 검사 화면 (서버 약속 4번을 쓰는 화면)
    return send_from_directory(FRONTEND, "index.html")


@app.get("/game")
def game():
    return send_from_directory(FRONTEND, "game.html")


@app.get("/train")
def train_page():
    # 자유 훈련 게임 "생활 속 피싱 신호 익히기" (A 11/19, docs/game_draft.html 시안을 사이트로 옮김)
    # 참고: 게임 점수는 장부에 넣지 않는다 (팀 결정 16번). 지금은 화면 안에서만 계산하고 어디에도 저장하지 않는다
    return send_from_directory(FRONTEND, "train.html")


@app.get("/admin")
def admin_page():
    # 회사 담당자용 관리자 화면 (회사 코드로 입장)
    return send_from_directory(FRONTEND, "admin.html")


@app.get("/manual")
def manual_page():
    # 보안 매뉴얼 화면 (C가 만드는 manual.html, A 11/02 주소 연결)
    # 참고: 파일이 아직 없으면 "준비 중" 안내를 보여 준다 (사이드 바 링크가 깨진 화면이 되지 않게)
    if os.path.exists(os.path.join(FRONTEND, "manual.html")):
        return send_from_directory(FRONTEND, "manual.html")
    return ('<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
            '<title>보안 매뉴얼</title><body style="font-family:system-ui,sans-serif;max-width:34rem;margin:3rem auto;padding:0 1.25rem">'
            '<h1>보안 매뉴얼</h1><p>준비 중이에요.</p><p><a href="/">처음으로</a></p></body></html>'), 200




@app.get("/img/<path:name>")
def img_file(name):
    # 하는 일: 로고·아이콘(B가 올리는 frontend/img/)을 보내 준다 (A 11/02)
    return send_from_directory(os.path.join(FRONTEND, "img"), name)


@app.post("/api/start")
def start():
    # 서버 약속 1번: 문진표 답과 직군을 받고, 익명 번호와 풀 시나리오(정답 빼고)를 돌려줌
    data = request.get_json(silent=True) or {}
    if data.get("mode") in MODES:
        return start_mode(data)
    if data.get("job") not in JOBS:
        return bad("직군을 골라 주세요.")
    if not isinstance(data.get("self_check"), dict):
        return bad("문진표 답이 없습니다.")
    # 하는 일: 다시 도전이면 같은 익명 번호를 쓰고, 1회차에 안 본 문제로 2회차를 낸다 (A 11/02)
    # 참고: 다시 도전은 화면에서 한 번만 열린다. 익명 번호 모양이 맞지 않으면 처음 체험처럼 새 번호를 준다
    retry = data.get("retry")
    if isinstance(retry, dict) and isinstance(retry.get("anon_id"), str) and ANON_ID.match(retry["anon_id"]) \
            and isinstance(retry.get("answers"), list):
        cards = [{k: s.get(k) for k in PUBLIC_FIELDS} for s in pick_retry(retry["answers"])]
        return jsonify({"anon_id": retry["anon_id"], "scenarios": cards, "round": 2})
    cards = [{k: s.get(k) for k in PUBLIC_FIELDS} for s in pick_scenarios(data["job"])]
    return jsonify({"anon_id": "U" + secrets.token_hex(3).upper(), "scenarios": cards, "round": 1})


def start_mode(data):
    # 서버 약속 1번 새 모양 (A 11/19): 개인용·기관용. 사전은 세트 A·B 중 무작위, 사후(retry)는 반대 세트
    # 받는 것: mode(personal/org), job(기관용만), self_check, target, revisit / 사후는 retry: {anon_id, answers}
    # 돌려주는 것: anon_id, scenarios(4개, 정답 빼고), round(1 사전 / 2 사후)
    # 이유: 팀 결정 3·8번. 만점이어도 모두 사후 체험, 처음과 반대 세트라 공정하게 비교된다
    mode = data["mode"]
    if mode == "org" and data.get("org_code") not in ORG_CODES:
        return bad("기관 코드를 확인해 주세요.")
    if mode == "org" and data.get("job") not in JOBS:
        return bad("직군을 골라 주세요.")
    if not isinstance(data.get("self_check"), dict):
        return bad("문진표 답이 없습니다.")
    if data.get("target") not in TARGETS[mode] or not isinstance(data.get("revisit"), bool):
        return bad("사전질문 답이 없습니다.")
    job = data.get("job") if mode == "org" else None
    retry = data.get("retry")
    if retry is not None:
        if not (isinstance(retry, dict) and isinstance(retry.get("anon_id"), str) and ANON_ID.match(retry["anon_id"])
                and isinstance(retry.get("answers"), list)):
            return bad("사후 체험 정보가 올바르지 않습니다.")
        pre = pre_set_of(retry["answers"], mode)
        if pre is None:
            return bad("사전 체험 기록이 올바르지 않습니다.")
        post = "B" if pre == "A" else "A"
        cards = [{k: s.get(k) for k in PUBLIC_FIELDS} for s in pick_set(mode, post, job)]
        return jsonify({"anon_id": retry["anon_id"], "scenarios": cards, "round": 2})
    cards = [{k: s.get(k) for k in PUBLIC_FIELDS} for s in pick_set(mode, random.choice(SETS), job)]
    return jsonify({"anon_id": "U" + secrets.token_hex(3).upper(), "scenarios": cards, "round": 1})


@app.post("/api/practice")
def practice():
    # 서버 약속 9번(새로 추가, A 11/19): 사전과 사후 사이 연쇄형 연습 카드(practice: true)를 정답 빼고 돌려준다
    # 이유: 팀 결정 15번. 연습 기록은 장부에 practice: true로 남아 비교 통계에서 빠진다
    # 참고: 답은 지금처럼 2번(/api/answer, chain: true)과 8번(/api/chain)으로 보낸다. 개인용·기관용 모두 같은 카드 (팀 논의 포인트)
    cards = [{k: s.get(k) for k in PUBLIC_FIELDS} for s in SCENARIOS.values() if s.get("practice")]
    if not cards:
        return bad("연습 카드가 없습니다.")
    return jsonify({"scenarios": cards[:1]})


GAME_ID = re.compile(r"^G[0-9A-F]{6}$")
GAME_INTS = {"play_no": 1000, "score": 100000, "caught": 500, "lost": 500, "wrong": 500, "taps": 2000,
             "retry_total": 500, "retry_ok": 500, "best_combo": 500}


@app.post("/api/train-log")
def train_log():
    # 서버 약속 10번 (A 11/20): 자유 훈련 한 판이 끝나면 화면이 보내는 기록을 장부와 따로 남긴다
    # 받는 것: player(이 기기의 익명 게임 번호 G+6자리), play_no(이 기기에서 몇 번째 판), score, caught(잡은 피싱),
    #          lost(놓친 피싱), wrong(정상을 누른 수), taps, retry_total(틀렸다가 다시 나온 문자 수), retry_ok(그중 맞힌 수), best_combo
    # 이유: 게임의 교육 효과(한 판 안의 즉각 교정, 판을 거듭할수록 정확도)를 시범 운영 숫자로 보여 주려고
    # 참고: 이름·별명은 받지 않는다. 숫자 범위를 벗어나면 저장하지 않는다. 저장에 실패해도 게임 화면에는 영향 없음
    data = request.get_json(silent=True) or {}
    player = data.get("player")
    if not (isinstance(player, str) and GAME_ID.match(player)):
        return bad("게임 번호가 올바르지 않습니다.")
    rec = {"player": player}
    for k, hi in GAME_INTS.items():
        v = data.get(k)
        if not (isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= hi):
            return bad("게임 기록이 올바르지 않습니다.")
        rec[k] = v
    if rec["retry_ok"] > rec["retry_total"] or rec["play_no"] < 1:
        return bad("게임 기록이 올바르지 않습니다.")
    rec["mode"] = "easy" if data.get("mode") == "easy" else "challenge"   # 수정 (A 11/30): 쉬움·도전 모드 구분. 예전 기록(칸 없음)은 도전 모드와 같은 규칙
    if not GAMELOG_READY:
        return jsonify({"logged": False})
    try:
        append_game(rec)
        return jsonify({"logged": True})
    except Exception as e:  # noqa: BLE001
        print("게임 기록 저장 실패:", type(e).__name__, str(e)[:120])
        return jsonify({"logged": False})


# ───────── 순위표 (서버 약속 11번, A 11/24) ─────────
# 제작팀 기록: 표(rankings)에 넣지 않고 여기 둔다. 지워지거나 덮이지 않게. 바꿀 때는 이 숫자만 고친다
# 참고: 실제로 낸 점수만 쓴다 (A가 11/24 바뀐 규칙으로 낸 최고 기록 3240). 전시 전에 팀원 기록이 더 높으면 갱신(팀원 기록에 맞춰 score 수정)
TEAM_RECORD = {"nick": "캐치피싱 제작팀", "score": 1540, "acc": 1000}   # acc: 정확도 천분율 (3240점 판은 100%)

# ── 작품 보안 점검 막기 (A 11/24): 점수 조작, 별명 칸 ──
# 11/24 막기 전 공격: 화면이 보낸 점수와 별명을 서버가 그대로 믿어서 999999점, 200자 별명, 코드 별명, 제작팀 사칭이 모두 올라갔다
# 막기: (1) 점수는 서버가 다시 계산한다. 게임 시작 때 서버가 서명한 시작표를 주고, 끝나면 화면이 "언제 어떤 카드를 눌렀는지"를 보낸다
#       (2) 별명은 서버에서 검사한다 (10자, 한글, 영어, 숫자, 띄어쓰기만, 사칭 금지, 다른 사람과 중복 금지, 처음 정하면 고정)
# 한계: 게임 규칙을 그대로 따르는 자동 프로그램이 실제로 플레이하는 것까지는 막지 못한다 (브라우저에서 도는 게임의 한계).
#       그래서 전시 1등 선물은 부스에서 플레이를 직접 보고 준다 (운영으로 막기)

def _load_train_cards():
    # 하는 일: 게임 화면(train.html)의 카드 목록 D를 서버도 읽는다. 카드 목록을 한 곳에만 두려고 (따로 두면 어긋날 수 있음)
    # 참고: 목록 안의 // 설명 줄은 빼고 읽는다. 읽지 못하면 순위표에 점수를 올릴 수 없다 (게임은 그대로)
    try:
        with open(os.path.join(FRONTEND, "train.html"), encoding="utf-8") as f:
            text = f.read()
        block = re.search(r"const D=(\[.*?\]\]);", text, re.S).group(1)
        block = "\n".join(line for line in block.split("\n") if not line.strip().startswith("//"))
        return json.loads(block)
    except Exception as e:  # noqa: BLE001
        print("게임 카드 읽기 실패:", type(e).__name__)
        return None


TRAIN_CARDS = _load_train_cards()
GAME_SECRET = (os.environ.get("HASH_SECRET") or secrets.token_hex(16)).encode()   # 시작표 서명 열쇠 (장부와 같은 비밀 값)
MIN_GAP_MS, LOCK_GAP_MS, MAX_TAPS = 100, 450, 120   # 누르기 사이 최소 간격, 틀린 뒤 잠김(0.5초, 여유 50), 한 판 최대 누르기
RATE_WIN_MS, RATE_MAX = 10000, 25   # 10초 안에 25번 넘게 누르면 사람 속도가 아니라고 본다 (정확한 자동 시험이 10초에 약 14번)
MULT = lambda c: 3 if c >= 10 else 2 if c >= 5 else 1.5 if c >= 3 else 1   # noqa: E731  (train.html의 콤보 배수와 같다)
NICK_RE = re.compile(r"^[가-힣ㄱ-ㅎㅏ-ㅣA-Za-z0-9]+( [가-힣ㄱ-ㅎㅏ-ㅣA-Za-z0-9]+)*$")
NICK_BANNED = ("제작팀", "관리자", "운영자", "캐치피싱", "catchphish", "admin")


def _sign(msg):
    return hmac.new(GAME_SECRET, msg.encode(), "sha256").hexdigest()[:32]


def _now_ms():
    return int(time.time() * 1000)


def _nick_norm(n):
    return n.replace(" ", "").lower()


def _check_nick(nick, player):
    # 하는 일: 새 별명을 검사한다. 문제가 있으면 (오류 문장, 상태 번호), 없으면 None
    if not isinstance(nick, str):
        return "별명이 올바르지 않습니다.", 400
    nick = nick.strip()
    if not (1 <= len(nick) <= 10) or not NICK_RE.match(nick):
        return "별명은 한글, 영어, 숫자로 10자까지 쓸 수 있어요.", 400
    if any(b in _nick_norm(nick) for b in NICK_BANNED):
        return "쓸 수 없는 별명이에요. 다른 별명을 써 주세요.", 400
    if _nick_norm(nick) in {_nick_norm(n) for n in other_nicks(player)}:
        return "이미 있는 별명이에요. 다른 별명을 써 주세요.", 409
    return None


def _stage_at(t):
    # 시작 뒤 t밀리초에 될 수 있는 가장 높은 단계 (20초마다 1, 2, 3단계. 시계 차이 1.5초 여유)
    t += 1500
    return 1 if t < 20000 else 2 if t < 40000 else 3


def _replay_score(events):
    # 하는 일: 화면이 보낸 기록으로 점수와 정확도(천분율)를 다시 계산한다. 규칙을 어긴 기록이면 None
    # 수정 (A 11/25): 정확도도 돌려준다 (같은 점수일 때 순위를 가르려고). 정확도 = 잡은 피싱 / 누른 횟수
    # events: [[시작 뒤 밀리초, 카드 번호(놓침은 -1), 그때 단계], ...] 시간 순서
    if not isinstance(events, list) or len(events) > 400:
        return None
    sc = cb = taps = hits = 0
    last_t, last_tap, last_wrong, stage = 0, None, None, 1
    tap_times = []
    for ev in events:
        if not (isinstance(ev, list) and len(ev) == 3 and all(isinstance(x, int) and not isinstance(x, bool) for x in ev)):
            return None
        t, i, st = ev
        if t < last_t or t > 180000 or st < stage or st > 3 or st > _stage_at(t):
            return None   # 시간이 거꾸로 가거나, 단계가 내려가거나, 시간보다 빨리 단계가 오르면 거절
        last_t, stage = t, st
        if i == -1:       # 놓친 피싱: 콤보만 끊긴다
            cb = 0
            continue
        if not (0 <= i < len(TRAIN_CARDS)):
            return None
        d = TRAIN_CARDS[i]
        if d[3] > st:
            return None   # 지금 단계에서 나올 수 없는 어려운 카드
        if last_tap is not None and t - last_tap < MIN_GAP_MS:
            return None   # 사람이 누를 수 없는 속도
        if last_wrong is not None and t - last_wrong < LOCK_GAP_MS:
            return None   # 틀린 뒤 0.5초 잠김 중에 누름
        taps += 1
        tap_times.append(t)
        if taps > MAX_TAPS or (len(tap_times) > RATE_MAX and t - tap_times[-RATE_MAX - 1] < RATE_WIN_MS):
            return None   # 너무 많이, 너무 빠르게 계속 누름
        last_tap = t
        if d[2] == 1:
            hits += 1
            cb += 1
            sc += round(10 * d[3] * MULT(cb))
        else:
            cb = 0
            sc = max(0, sc - 10 * st)
            last_wrong = t
    return sc, (hits * 1000 // taps if taps else 0)


def _team():
    # 하는 일: 지금 제작팀 기록. 코드 속 숫자(TEAM_RECORD, 팀원 기록을 캡처로 받아 고침)와
    #   DB 기록(A가 결과 화면에서 회사 코드로 올림, A 11/25) 중 높은 쪽 (점수, 그다음 정확도)
    try:
        db = get_team()
    except Exception as e:  # noqa: BLE001
        print("제작팀 기록 읽기 실패:", type(e).__name__)
        db = None
    base = (TEAM_RECORD["score"], TEAM_RECORD["acc"])
    return max(base, db) if db else base


def _rank_list(me=None):
    # 하는 일: 표의 위 10명과 제작팀 기록을 합쳐 높은 점수 순 10명을 돌려준다. 다른 사람의 게임 번호는 보내지 않는다
    # 수정 (A 11/25): 점수가 같으면 정확도가 높은 사람이 위. 정확도는 % (소수점 버림)로 보여 준다
    ts, ta = _team()
    rows = [{"nick": TEAM_RECORD["nick"], "score": ts, "acc": ta, "team": True}]
    rows += [{"nick": r["nick"], "score": r["score"], "acc": r["acc"], "me": r["player"] == me} for r in rank_top(10)]
    rows.sort(key=lambda r: (-r["score"], -r["acc"]))   # 둘 다 같으면 제작팀, 그다음 먼저 낸 사람이 위 (넘어야 1등)
    for r in rows:
        r["acc"] = r["acc"] // 10
    return rows[:10]


@app.get("/api/rank")
def rank_get():
    if not RANK_READY:
        return jsonify({"ready": False})
    try:
        return jsonify({"ready": True, "top": _rank_list()})
    except Exception as e:  # noqa: BLE001
        print("순위표 불러오기 실패:", type(e).__name__, str(e)[:120])
        return jsonify({"ready": False})


def _check_game(player, token, events):
    # 하는 일: 시작표와 누른 기록을 검사하고 (점수, 정확도, 시작표 번호)를 돌려준다. 문제가 있으면 None
    # 1) 시작표: 서명이 맞는지, 이 사람 것인지, 60초가 지났는지, 너무 오래되지 않았는지 (처음 쓰는지는 저장 직전에 claim_token)
    try:
        p, start, nonce, sig = token.split(".")
        start = int(start)
    except Exception:  # noqa: BLE001
        return None
    if not hmac.compare_digest(sig, _sign(f"{p}.{start}.{nonce}")) or p != player:
        return None
    age = _now_ms() - start
    if age < 55000 or age > 30 * 60 * 1000:
        return None
    # 2) 점수 다시 계산
    replay = _replay_score(events)
    return None if replay is None else (replay[0], replay[1], nonce)


@app.post("/api/rank/team")
def rank_team():
    # 서버 약속 13번 (A 11/25): 결과 화면 숨은 입구(제목 7번 누르기)에서 회사 코드를 넣으면 이번 판을 제작팀 기록으로 올린다
    # 이유: 전시 날 관람객이 기록을 쉽게 깨면 A가 어디서든(집, 폰) 바로 기록을 올려 난이도를 지키려고 (A 아이디어, 카페 키오스크 관리자 입구처럼)
    # 참고: 숨은 입구는 편의일 뿐, 지키는 것은 회사 코드와 틀린 시도 막기(관리자 화면과 같은 admin_guard)다.
    #       점수는 회사 코드가 맞아도 서버가 누른 기록으로 다시 계산한 값만 쓴다. 지금 제작팀 기록보다 높을 때만 바꾼다
    data = request.get_json(silent=True) or {}
    err = _check_company_code(data)
    if err:
        return err
    player = data.get("player")
    if not (isinstance(player, str) and GAME_ID.match(player)):
        return bad("게임 번호가 올바르지 않습니다.")
    if not RANK_READY or TRAIN_CARDS is None:
        return jsonify({"ready": False})
    checked = _check_game(player, data.get("token"), data.get("events"))
    if checked is None:
        return bad("게임 기록을 확인할 수 없어요.")
    score, acc, nonce = checked
    try:
        cur = _team()
        if (score, acc) <= cur:
            return jsonify({"ready": True, "updated": False, "score": score, "team": {"score": cur[0], "acc": cur[1] // 10}})
        if not claim_token(nonce):
            return bad("이미 낸 게임이에요.")
        set_team(score, acc)
        return jsonify({"ready": True, "updated": True, "score": score, "team": {"score": score, "acc": acc // 10}})
    except Exception as e:  # noqa: BLE001
        print("제작팀 기록 저장 실패:", type(e).__name__, str(e)[:120])
        return jsonify({"ready": False})


@app.post("/api/train-start")
def train_start():
    # 서버 약속 12번 (A 11/24): 게임을 시작할 때 서버가 서명한 시작표를 준다. 순위표에 낼 때 이 시작표가 있어야 한다
    # 이유: 시작 시각을 서버가 기억해야 "60초를 실제로 했는지" 확인할 수 있다. 서명이 있어 시작표를 지어낼 수 없다
    data = request.get_json(silent=True) or {}
    player = data.get("player")
    if not (isinstance(player, str) and GAME_ID.match(player)):
        return bad("게임 번호가 올바르지 않습니다.")
    body = f"{player}.{_now_ms()}.{secrets.token_hex(8)}"
    return jsonify({"token": f"{body}.{_sign(body)}"})


@app.post("/api/rank")
def rank_post():
    # 서버 약속 11번: 한 판 끝난 기록과 별명을 받아 순위표에 올린다 (한 사람 한 줄, 최고 점수만)
    # 받는 것: player(게임 번호), token(시작표), events(누른 기록), nick(별명. 이미 정한 사람은 무시)
    # 돌려주는 것: {"ready": true, "score": 서버가 계산한 점수, "best", "new_top", "nick", "top"}
    # 수정 (A 11/24, 작품 보안 점검 막기): 화면이 보낸 점수는 받지 않는다. 시작표와 누른 기록으로 서버가 다시 계산한다
    data = request.get_json(silent=True) or {}
    player, token, events = data.get("player"), data.get("token"), data.get("events")
    if not (isinstance(player, str) and GAME_ID.match(player)):
        return bad("게임 번호가 올바르지 않습니다.")
    if not RANK_READY or TRAIN_CARDS is None:
        return jsonify({"ready": False})
    checked = _check_game(player, token, events)
    if checked is None:
        return bad("게임 기록을 확인할 수 없어요.")
    score, acc, nonce = checked
    try:
        # 3) 별명: 이미 정한 사람은 그 별명 그대로, 처음이면 검사
        nick = nick_of(player)
        if nick is None:
            err = _check_nick(data.get("nick"), player)
            if err:
                return jsonify({"error": err[0]}), err[1]
            nick = data.get("nick").strip()
        if not claim_token(nonce):
            return bad("이미 낸 게임이에요.")
        before = max([_team()] + [(r["score"], r["acc"]) for r in rank_top(1)])
        out = rank_submit(player, nick, score, acc)
        return jsonify({"ready": True, "score": score, "best": out["best"], "nick": out["nick"],
                        "new_top": out["improved"] and (score, acc) > before, "top": _rank_list(player)})
    except Exception as e:  # noqa: BLE001
        print("순위표 저장 실패:", type(e).__name__, str(e)[:120])
        return jsonify({"ready": False})


@app.post("/api/answer")
def answer():
    # 서버 약속 2번: 고른 행동을 받아 서버가 채점하고, 해설 재료를 돌려줌
    data = request.get_json(silent=True) or {}
    card = SCENARIOS.get(data.get("scenario_id"))
    if card is None:
        return bad("없는 시나리오입니다.")
    if data.get("choice") not in CHOICES:
        return bad("행동은 click, call, official 중 하나여야 합니다.")
    ok, over = grade(card, data["choice"])
    analysis = analyze_card(card)
    # 하는 일: 연쇄형 체험을 아는 새 화면(chain: true)이 연쇄형 카드에서 '링크 열기'를 고르면, 해설 대신 2단계 화면을 돌려준다
    # 이유: 연쇄형(D)은 단계를 직접 겪으며 배우게 하려고 (10/28 제안, B 문장 확정 10/29)
    # 참고: 장부에는 체험이 끝난 뒤 /api/chain에서 한 줄만 저장한다. 옛 화면은 chain을 안 보내서 지금처럼 동작한다
    is_chain = bool(data.get("chain")) and bool(card.get("chain"))
    if is_chain and data["choice"] == "click":
        return jsonify({"chain_step": chain_step(card, 2)})
    stopped = ({"official": 1, "call": 0}.get(data["choice"]) if is_chain else None)
    logged = save_to_ledger(data, card, data["choice"], ok, over, analysis, stopped)
    # 문자 카드의 본문 압박 문구(text_clues)는 final_answer에서 함께 만든다 (A 10/29, 점수·결과지·장부와 별도)
    return jsonify(final_answer(card, ok, over, analysis, card["explanation"], logged, stopped))


@app.post("/api/chain")
def chain():
    # 서버 약속 8번(새로 추가): 연쇄형 카드의 2·3단계에서 고른 행동을 받아 다음 단계나 마지막 해설을 돌려준다
    # 하는 일: action이 stop이면 그 단계에서 멈춤, continue면 다음 단계로. 마지막 단계에서 continue면 끝까지 진행(0)
    # 이유: 연쇄형(D) 체험. 채점은 지금 규칙 그대로라 2단계 이후는 모두 오답(1단계 공식 확인만 정답)
    # 참고: 서버는 기억하지 않는다. 화면이 보낸 단계 번호를 믿는다 (결과 3번과 같은 방식)
    data = request.get_json(silent=True) or {}
    card = SCENARIOS.get(data.get("scenario_id"))
    if card is None or not card.get("chain"):
        return bad("연쇄형 카드가 아닙니다.")
    last = len(card["chain"]) + 1  # 마지막 단계 번호 (1단계 + 추가 단계 수)
    step, action = data.get("step"), data.get("action")
    if not isinstance(step, int) or not 2 <= step <= last or action not in ("continue", "stop"):
        return bad("단계 번호나 행동이 맞지 않습니다.")
    if action == "continue" and step < last:
        return jsonify({"chain_step": chain_step(card, step + 1)})
    info = card["chain"][step - 2]
    if action == "stop":
        stopped, explanation = step, info.get("stop_explanation") or card["explanation"]
    else:
        stopped, explanation = 0, info.get("end_explanation") or card["explanation"]
    ok, over = grade(card, "click")
    analysis = analyze_card(card)
    logged = save_to_ledger(data, card, "click", ok, over, analysis, stopped)
    return jsonify(final_answer(card, ok, over, analysis, explanation, logged, stopped))


@app.get("/favicon.ico")
def favicon():
    # 하는 일: 사이트 아이콘 요청에 '내용 없음'으로 답한다 / 이유: 브라우저 개발자 도구의 빨간 오류(404)를 없애려고
    return "", 204


def org_records(entries):
    # 하는 일: 관리자 통계에 쓸 기록만 남긴다. 연쇄형 연습 기록과 개인용 기록을 뺀다 (A 11/19)
    # 이유: 팀 결정 15번 (연습 기록은 비교 통계에서 뺌). 관리자 화면은 기관 직원 교육 결과라 개인용 기록을 섞지 않는다
    # 참고: 예전 기록은 mode 칸이 없어서 그대로 기관용으로 본다. 개인용 통계는 따로 만든다 (11/20)
    out = []
    for e in entries:
        r = e.get("record") if isinstance(e, dict) else None
        if isinstance(r, dict) and (r.get("practice") or r.get("mode") == "personal"):
            continue
        out.append(e)
    return out


def achievement(entries):
    # 하는 일: 사전·사후를 모두 마친 사람마다 성취도(사후 맞힌 수 - 사전 맞힌 수)를 계산하고 기관별·대상별로 모은다 (A 11/20)
    # 이유: 교수님 피드백 "사전과 사후의 차이를 성취도로, 기관별 또는 개인별로 모아서"
    # 참고: 맞힌 수 = 막은 피싱 + 바로 처리한 정상 메시지 (4문제 중). 새 흐름(mode 칸) 기록만, 연쇄형 연습은 뺀다.
    #       같은 문제를 두 번 보냈으면 처음 답만 센다. 사전 4개·사후 4개를 다 푼 사람만 넣는다
    people = {}
    for e in entries:
        r = e.get("record") if isinstance(e, dict) else None
        if not (isinstance(r, dict) and r.get("mode") in MODES) or r.get("practice"):
            continue
        p = people.setdefault(r.get("anon_id"), {"mode": r["mode"], "org_code": r.get("org_code"), "target": r.get("target"),
                                                  "revisit": r.get("revisit"), "device_repeat": False, 1: {}, 2: {},
                                                  "first_at": e.get("created_at"), "last_at": e.get("created_at")})
        # 하는 일: 이 사람의 첫 기록과 마지막 기록 시각 (A 11/22, 관리자 화면 "시범 운영 기간만 보기"에 씀)
        at = e.get("created_at")
        if at:
            p["first_at"] = min(p["first_at"] or at, at)
            p["last_at"] = max(p["last_at"] or at, at)
        if r.get("device_repeat"):
            p["device_repeat"] = True
        rnd = 2 if r.get("round") == 2 else 1
        sid = r.get("scenario_id")
        if sid in p[rnd]:
            continue
        p[rnd][sid] = bool(r.get("is_correct")) and not r.get("over_suspicion")
    rows = []
    for anon, p in people.items():
        if len(p[1]) != 4 or len(p[2]) != 4:
            continue
        pre, post = sum(p[1].values()), sum(p[2].values())
        rows.append({"anon_id": anon, "mode": p["mode"], "org_code": p["org_code"], "target": p["target"],
                     "revisit": p["revisit"], "device_repeat": p["device_repeat"], "pre": pre, "post": post, "gain": post - pre,
                     "trial": bool(p["first_at"] and p["last_at"] and TRIAL_START <= str(p["first_at"]) and str(p["last_at"]) < TRIAL_END)})
    # 참고: 기관별·대상별 평균은 관리자 화면이 계산한다 ("처음 참여만 보기"를 화면에서 바로 바꿀 수 있게)
    return {"people": rows, "org_names": ORG_CODES}


def train_summary():
    # 하는 일: 자유 훈련 기록(장부와 다른 표)을 모아 게임 교육 효과 숫자를 만든다 (A 11/20)
    # 참고: 정확도 = 잡은 피싱 / (잡은 피싱 + 정상을 누른 수). 첫 판과 두 번째 판 이후를 나눠 본다
    if not GAMELOG_READY:
        return None
    games = [g["record"] for g in load_games()]
    if not games:
        return {"plays": 0}
    acc = lambda g: g["caught"] / (g["caught"] + g["wrong"]) if (g["caught"] + g["wrong"]) else None
    def avg_acc(items):
        v = [a for a in (acc(g) for g in items) if a is not None]
        return round(sum(v) / len(v), 3) if v else None
    rt, ro = sum(g["retry_total"] for g in games), sum(g["retry_ok"] for g in games)
    multi = {g["player"] for g in games if g["play_no"] >= 2}
    return {"plays": len(games), "players": len({g["player"] for g in games}),
            "retry_total": rt, "retry_ok": ro, "retry_rate": round(ro / rt, 3) if rt else None,
            "acc_first": avg_acc([g for g in games if g["play_no"] == 1 and g["player"] in multi]),
            "acc_later": avg_acc([g for g in games if g["play_no"] >= 2]), "multi_players": len(multi)}


def first_round(entries):
    # 하는 일: 장부에서 1회차 기록만 남긴다 (round 칸이 없거나 1인 기록) (A 11/02)
    # 이유: 기존 통계(참여 인원, 직군별 오답률 등)는 1회차만으로 계산해 시범 운영 숫자와 같은 기준으로 비교하려고
    # 수정 (A 11/19): 연습 기록과 개인용 기록도 뺀다 (org_records)
    return [e for e in org_records(entries) if not (isinstance(e.get("record"), dict) and e["record"].get("round", 1) != 1)]


def retry_effect(entries):
    # 하는 일: 1회차와 2회차(처음 보는 문제)를 모두 한 사람만 모아, 피싱을 막은 비율과 정상 업무를 처리한 비율을 회차별로 비교한다 (A 11/02)
    # 이유: 교수님 피드백 "플레이한 뒤 결과가 달라져 교육 효과가 있다는 것을 보여 주기". 회사가 교육 효과를 확인하는 숫자
    # 참고: 비율은 그 사람들의 답을 모두 합쳐 계산한다. 사람마다 1회차보다 피싱을 더 막았으면 나아짐, 덜 막았으면 나빠짐으로 센다
    people = {}
    for e in entries:
        r = e.get("record") if isinstance(e, dict) else None
        if not isinstance(r, dict) or not isinstance(r.get("anon_id"), str):
            continue
        rd = 2 if r.get("round") == 2 else 1
        p = people.setdefault(r["anon_id"], {1: [0, 0, 0, 0], 2: [0, 0, 0, 0]})   # 피싱 수, 막은 수, 정상 수, 처리한 수
        if r.get("is_phishing"):
            p[rd][0] += 1; p[rd][1] += 1 if r.get("is_correct") else 0
        else:
            p[rd][2] += 1; p[rd][3] += 0 if r.get("over_suspicion") else 1
    both = [p for p in people.values() if p[1][0] + p[1][2] and p[2][0] + p[2][2]]
    if not both:
        return {"people": 0}
    rate = lambda a, b: round(a / b, 3) if b else None
    tot = {rd: [sum(p[rd][i] for p in both) for i in range(4)] for rd in (1, 2)}
    pr = lambda p, rd: p[rd][1] / p[rd][0] if p[rd][0] else 0
    return {
        "people": len(both),
        "round1": {"phishing_blocked": rate(tot[1][1], tot[1][0]), "normal_handled": rate(tot[1][3], tot[1][2])},
        "round2": {"phishing_blocked": rate(tot[2][1], tot[2][0]), "normal_handled": rate(tot[2][3], tot[2][2])},
        "improved": sum(1 for p in both if pr(p, 2) > pr(p, 1)),
        "same": sum(1 for p in both if pr(p, 2) == pr(p, 1)),
        "worse": sum(1 for p in both if pr(p, 2) < pr(p, 1)),
    }


def job_compare(job, anon, wrong, played):
    # 하는 일: 장부에 쌓인 같은 직군 사람들의 평균 오답률과 내 오답률을 함께 돌려준다 (A 10/30)
    # 이유: 신청서 ⑤ "집계 결과 기반 개인별 맞춤 피드백". 내 결과를 전체 집계와 비교해 보여 주려고
    # 참고: 평균에는 내 기록을 넣지 않는다. 계산은 관리자 통계와 같은 C의 compute_stats를 쓰므로,
    #       같은 직군이 3명 미만이면 평균이 없어 None(화면에 안 나옴). 장부를 못 읽어도 결과 화면은 그대로 나온다
    if job not in JOBS or not (LEDGER_READY and STATS_READY) or not played:
        return None
    try:
        others = [e for e in first_round(load_entries())
                  if not (isinstance(e.get("record"), dict) and e["record"].get("anon_id") == anon)]
        avg = compute_stats(others)["wrong_rate_by_job"].get(job)
    except Exception as e:  # noqa: BLE001
        print("직군 비교 계산 실패:", type(e).__name__)
        return None
    if avg is None:
        return None
    return {"avg": avg, "mine": round(wrong / played, 3)}


@app.post("/api/result")
def result():
    # 서버 약속 3번: DB 연결 전이라 화면이 보낸 선택 목록으로 다시 채점해 결과를 만든다
    data = request.get_json(silent=True) or {}
    answers = data.get("answers")
    q1 = (data.get("self_check") or {}).get("Q1")
    if not isinstance(answers, list) or not answers or not isinstance(q1, int) or not 1 <= q1 <= 5:
        return bad("결과를 계산할 정보가 부족합니다.")
    wrong, over, missed, wrong_choices = 0, 0, {}, {}
    phishing, normal = 0, 0   # 피싱 카드 수, 정상 카드 수 (두 점수의 분모, A 10/30)
    for a in answers:
        card = SCENARIOS.get(a.get("scenario_id")) if isinstance(a, dict) else None
        if card is None or a.get("choice") not in CHOICES:
            return bad("선택 목록이 올바르지 않습니다.")
        # 수정 (A 11/19): 연쇄형 연습 카드는 점수에 넣지 않는다 (팀 결정 15번)
        if card.get("practice") and data.get("mode") in MODES:
            continue
        ok, o = grade(card, a["choice"])
        over += o
        if card.get("is_phishing"):
            phishing += 1
        else:
            normal += 1
        if not ok:
            wrong += 1
            wrong_choices[a["choice"]] = wrong_choices.get(a["choice"], 0) + 1
            for t in (card.get("case_type") or "").split("+"):
                if t:
                    missed[t] = missed.get(t, 0) + 1
    played = phishing + normal
    if not played:
        return bad("결과를 계산할 정보가 부족합니다.")
    correct = played - wrong
    if q1 >= 4 and wrong > 0:
        gap = f"자신 있다고 하셨지만 이번엔 {wrong}번 속으셨어요."
    elif q1 <= 2 and wrong == 0:
        gap = "자신 없다고 하셨지만 모두 잘 막으셨어요."
    elif wrong == 0:
        gap = "모든 피싱을 잘 막으셨어요."
    else:
        gap = f"{played}문제 중 {wrong}번 속으셨어요."
    weak = sorted(missed, key=lambda t: -missed[t])
    return jsonify({
        "job_compare": job_compare(data.get("job"), data.get("anon_id"), wrong, played),
        # 하는 일: 결과 화면의 두 점수 (A 10/30). 막은 피싱 = 피싱 카드에서 맞힌 수, 처리한 업무 = 정상 카드에서 확인 없이 바로 처리한 수
        # 이유: "모두 공식 확인"만 눌러도 만점이 되던 구조를 보완. 근거 없이 전부 의심하면 처리한 업무가 0이 된다
        # 참고: 채점(정답·오답)과 장부·관리자 통계는 그대로. 피싱에서 확인한 것은 업무 지연으로 세지 않는다
        "phishing_total": phishing,
        "phishing_blocked": phishing - wrong,
        "normal_total": normal,
        "normal_handled": normal - over,
        "played": played,
        "correct": correct,
        "wrong": wrong,
        "over_suspicion": over,
        "confidence": q1,
        "accuracy": round(correct / played * 100),
        "gap_message": gap,
        "weak_types": [CASE_NAMES[t] for t in weak if t in CASE_NAMES],
        # 참고: 하나도 안 속었지만 진짜 업무까지 확인한 판(과잉 의심)에는 팁을 보내지 않는다 (A 10/30).
        #       결과 화면의 노란 상자가 그 설명을 하고, 칭찬 문장과 반대 말이 되지 않게 하려고
        "tips": [] if (wrong == 0 and over > 0) else (make_tips(missed, wrong_choices) if make_tips else [CASE_TIPS[t] for t in weak if t in CASE_TIPS][:2]),
    })


@app.post("/api/check-url")
def check_url():
    # 서버 약속 4번: 화면이 {"url": "..."}를 보내면 결과지 6칸을 돌려줌
    data = request.get_json(silent=True) or {}
    url = data.get("url", "")
    if not isinstance(url, str):
        return bad("링크는 글자로 보내야 합니다.")
    try:
        return jsonify(analyze_url(url))
    except ValueError as e:
        return bad(str(e))
    except Exception:
        return jsonify({"error": "분석 중 문제가 생겼습니다. 잠시 후 다시 시도해 주세요."}), 500


# ───────── 관리자 (서버 약속 5, 6번) ─────────
# 회사 코드는 Vercel 환경 변수 COMPANY_CODE에만 둔다. 저장소·문서에 코드 값을 적지 않는다.

def _client_ip():
    # 하는 일: 접속한 곳(IP)을 찾는다. Vercel이 붙여 주는 x-real-ip를 먼저 쓴다
    # 참고: x-forwarded-for는 맨 앞 값만 쓴다. 다시 공격 때 이 머리말을 바꿔 보내 우회되는지 확인한다
    ip = request.headers.get("x-real-ip") or (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    return ip or request.remote_addr or "unknown"


def _locked_reply(sec):
    mins = max(1, -(-sec // 60))   # 남은 분 (올림)
    res = jsonify({"error": f"여러 번 틀려서 잠시 막혔습니다. {mins}분 뒤 다시 시도해 주세요."})
    res.headers["Retry-After"] = str(sec)
    return res, 429


def _check_company_code(data):
    # 수정 (A 11/24, 작품 보안 점검): 틀린 시도를 막는다. 5번 틀리면 10분, 다시 잠길 때마다 두 배 (admin_guard.py)
    #   잠긴 동안은 맞는 코드도 받지 않는다. 그래야 잠긴 동안 계속 맞혀 보는 공격이 의미가 없다
    #   막기 기록(DB)에 문제가 생기면 막기만 건너뛰고 회사 코드 검사는 그대로 한다 (관리자 화면이 멈추지 않게)
    expected = os.environ.get("COMPANY_CODE")
    if not expected:
        return jsonify({"error": "관리자 화면이 아직 설정되지 않았습니다. (회사 코드 미설정)"}), 503
    ip = _client_ip()
    if GUARD_READY:
        try:
            left = locked_seconds(ip)
            if left:
                return _locked_reply(left)
        except Exception as e:  # noqa: BLE001
            print("관리자 막기 확인 실패:", type(e).__name__)
    given = data.get("company_code")
    if not isinstance(given, str) or not hmac.compare_digest(given, expected):
        if GUARD_READY:
            try:
                left = record_fail(ip)
                if left:
                    return _locked_reply(left)
            except Exception as e:  # noqa: BLE001
                print("관리자 막기 기록 실패:", type(e).__name__)
        return jsonify({"error": "회사 코드가 맞지 않습니다."}), 401
    if GUARD_READY:
        try:
            record_success(ip)
        except Exception as e:  # noqa: BLE001
            print("관리자 막기 초기화 실패:", type(e).__name__)
    return None


@app.post("/api/admin/stats")
def admin_stats():
    # 서버 약속 5번: 장부 전체를 불러와 C의 compute_stats로 계산한 결과를 그대로 돌려준다
    # 돌려주는 모양 (설계 A 기준, C의 stats.py):
    # {"connected": true, "participants": 37,
    #  "wrong_rate_by_job": {"hr": 0.42, ...},          # 직군별 오답률 (0~1). 인원 3명 미만 직군은 빠짐
    #  "weak_types": [{"type": "기관 사칭", "count": 21}, ...],   # 많이 속은 유형
    #  "confidence_gap": {"confident_wrong_rate": 0.38, "unconfident_wrong_rate": 0.29},  # 자신감 vs 실제
    #  "over_suspicion_rate": 0.18}                       # 정상 메시지 과잉 의심 비율
    # 참고: 기록이 없어서 계산할 수 없는 비율은 0이 아니라 null로 온다. 회사 코드가 맞아야 계산한다
    data = request.get_json(silent=True) or {}
    err = _check_company_code(data)
    if err:
        return err
    if not (LEDGER_READY and STATS_READY):
        return jsonify({"connected": False, "message": "장부나 통계 코드를 불러오지 못해 통계를 보여 줄 수 없습니다."})
    try:
        # 수정 (A 11/02): 기존 통계는 1회차 기록만으로 계산하고, 다시 도전 효과(retry_effect)를 함께 보낸다
        entries = load_entries()
        out = compute_stats(first_round(entries))
        out["retry_effect"] = retry_effect(org_records(entries))
        out["achievement"] = achievement(entries)
        try:
            out["train"] = train_summary()
        except Exception as e:  # noqa: BLE001
            print("게임 기록 집계 실패:", type(e).__name__)
            out["train"] = None
        return jsonify(out)
    except Exception as e:  # noqa: BLE001
        # 참고: DB 주소가 로그에 남지 않게 오류 종류와 앞부분만 적는다
        print("통계 계산 실패:", type(e).__name__, str(e)[:120])
        return jsonify({"error": "통계를 불러오지 못했습니다. 잠시 후 다시 시도해 주세요."}), 500


@app.post("/api/admin/verify")
def admin_verify():
    # 서버 약속 6번: C의 verify_ledger로 장부 전체와 마지막 기록 표시(head)를 검사한 결과를 그대로 돌려준다
    # 하는 일: 이상 없으면 {"ok": true, "count": 개수}, 문제가 있으면 {"ok": false, "broken_seq": 번호, "reason": 이유}
    # 이유: 기록이 몰래 바뀌거나 중간에 지워졌는지 관리자가 직접 확인하게 하려고 (증적 로그)
    # 참고: 관리자 화면(admin.html)은 이 모양을 이미 보여 줄 수 있다. 회사 코드가 맞아야 검사한다
    data = request.get_json(silent=True) or {}
    err = _check_company_code(data)
    if err:
        return err
    if not LEDGER_READY:
        return jsonify({"connected": False, "message": "장부 코드를 불러오지 못해 검사할 수 없습니다."})
    try:
        return jsonify(verify_ledger())   # head(마지막 기록 표시)를 먼저 읽고 장부 전체를 검사 (C의 ledger_v2)
    except Exception as e:  # noqa: BLE001
        print("기록 검사 실패:", type(e).__name__, str(e)[:120])
        return jsonify({"error": "기록을 불러오지 못했습니다. 잠시 후 다시 시도해 주세요."}), 500
