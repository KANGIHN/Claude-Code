#!/usr/bin/env python3
"""코레일 취소표 모니터링 + 텔레그램 알람 스크립트"""

import os
import sys
import time
import logging
from datetime import datetime

import requests
from dotenv import load_dotenv

sys.path.insert(0, os.path.dirname(__file__))
from korail2 import Korail, KorailError, NeedToLoginError, NoResultsError, TrainType, ReserveOption, AdultPassenger

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger(__name__)

KORAIL_ID = os.environ["KORAIL_ID"]
KORAIL_PW = os.environ["KORAIL_PW"]
DEP_STATION = os.environ["DEP_STATION"]
ARR_STATION = os.environ["ARR_STATION"]
TRAIN_DATE = os.environ["TRAIN_DATE"]
TRAIN_TIME = os.getenv("TRAIN_TIME", "000000")
CHECK_INTERVAL = int(os.getenv("CHECK_INTERVAL", "60"))
TELEGRAM_TOKEN = os.environ["TELEGRAM_TOKEN"]
TELEGRAM_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]
AUTO_RESERVE = os.getenv("AUTO_RESERVE", "false").lower() == "true"

_TRAIN_TYPE_ENV = os.getenv("TRAIN_TYPE", "ALL")
TRAIN_TYPE_MAP = {
    "KTX": TrainType.KTX,
    "SAEMAEUL": TrainType.SAEMAEUL,
    "MUGUNGHWA": TrainType.MUGUNGHWA,
    "ITX_SAEMAEUL": TrainType.ITX_SAEMAEUL,
    "ITX_CHEONGCHUN": TrainType.ITX_CHEONGCHUN,
    "TONGGUEN": TrainType.TONGGUEN,
    "ALL": TrainType.ALL,
}
TRAIN_TYPE = TRAIN_TYPE_MAP.get(_TRAIN_TYPE_ENV.upper(), TrainType.ALL)


def send_telegram(message: str) -> None:
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    try:
        resp = requests.post(
            url,
            json={"chat_id": TELEGRAM_CHAT_ID, "text": message, "parse_mode": "HTML"},
            timeout=10,
        )
        resp.raise_for_status()
        log.info("텔레그램 알람 전송 완료")
    except requests.RequestException as e:
        log.error("텔레그램 전송 실패: %s", e)


def login_korail(retry: int = 3) -> Korail:
    for attempt in range(1, retry + 1):
        try:
            korail = Korail(KORAIL_ID, KORAIL_PW, auto_login=True)
            if korail.logined:
                log.info("코레일 로그인 성공 (%s)", korail.name)
                return korail
            raise KorailError("로그인 응답이 실패 상태입니다", "LOGIN_FAIL")
        except KorailError as e:
            log.warning("로그인 시도 %d/%d 실패: %s", attempt, retry, e)
            if attempt < retry:
                time.sleep(5)
    raise RuntimeError("코레일 로그인에 반복적으로 실패했습니다. 계정 정보를 확인하세요.")


def format_train_message(train, reserved: bool = False) -> str:
    dep_dt = (
        f"{train.dep_date[:4]}-{train.dep_date[4:6]}-{train.dep_date[6:]} "
        f"{train.dep_time[:2]}:{train.dep_time[2:4]}"
    )
    arr_time = f"{train.arr_time[:2]}:{train.arr_time[2:4]}"

    seat_parts = []
    if train.has_general_seat():
        seat_parts.append("일반실")
    if train.has_special_seat():
        seat_parts.append("특실")

    status = "예약 완료!" if reserved else "취소표 발생!"
    lines = [
        f"🚄 <b>{status}</b>",
        f"[{train.train_type_name} {train.train_no}] {train.dep_name} → {train.arr_name}",
        f"출발: {dep_dt}  도착: {arr_time}",
        f"잔여 좌석: {', '.join(seat_parts)}",
    ]
    if not reserved:
        lines.append("지금 바로 예약하세요: https://www.letskorail.com/")
    return "\n".join(lines)


def check_and_alert(korail: Korail) -> list:
    passengers = [AdultPassenger()]
    try:
        # include_no_seats=True로 모든 열차 조회 후 has_seat()로 필터링
        # → 이전에 매진이었다가 취소표가 난 열차도 감지 가능
        trains = korail.search_train(
            DEP_STATION,
            ARR_STATION,
            TRAIN_DATE,
            TRAIN_TIME,
            TRAIN_TYPE,
            passengers,
            include_no_seats=False,
        )
    except NoResultsError:
        return []
    except NeedToLoginError:
        raise

    alerted = []
    for train in trains:
        log.info(
            "취소표 발견: %s %s %s→%s 출발 %s:%s",
            train.train_type_name,
            train.train_no,
            train.dep_name,
            train.arr_name,
            train.dep_time[:2],
            train.dep_time[2:4],
        )

        reserved = False
        if AUTO_RESERVE:
            try:
                option = (
                    ReserveOption.GENERAL_FIRST
                    if train.has_general_seat()
                    else ReserveOption.SPECIAL_FIRST
                )
                reservation = korail.reserve(train, passengers, option)
                if reservation:
                    log.info("자동 예약 성공: 예약번호 %s", reservation.rsv_id)
                    reserved = True
            except KorailError as e:
                log.error("자동 예약 실패: %s", e)

        send_telegram(format_train_message(train, reserved))
        alerted.append(train)

    return alerted


def main() -> None:
    log.info(
        "모니터링 시작 | %s → %s | %s | 간격 %d초 | 자동예약=%s",
        DEP_STATION,
        ARR_STATION,
        TRAIN_DATE,
        CHECK_INTERVAL,
        AUTO_RESERVE,
    )

    date_fmt = f"{TRAIN_DATE[:4]}-{TRAIN_DATE[4:6]}-{TRAIN_DATE[6:]}"
    send_telegram(
        f"✅ <b>코레일 취소표 모니터링 시작</b>\n"
        f"{DEP_STATION} → {ARR_STATION} | {date_fmt}\n"
        f"확인 간격: {CHECK_INTERVAL}초"
    )

    korail = login_korail()
    consecutive_errors = 0

    while True:
        try:
            now = datetime.now().strftime("%H:%M:%S")
            log.info("[%s] 취소표 확인 중...", now)
            found = check_and_alert(korail)

            if found:
                consecutive_errors = 0
                if AUTO_RESERVE:
                    log.info("자동 예약 완료. 앱/웹에서 결제를 진행하세요.")
            else:
                log.info("현재 취소표 없음. %d초 후 재확인.", CHECK_INTERVAL)
            consecutive_errors = 0

        except NeedToLoginError:
            log.warning("세션 만료. 재로그인 시도 중...")
            consecutive_errors += 1
            if consecutive_errors >= 3:
                try:
                    korail = login_korail()
                    consecutive_errors = 0
                except RuntimeError as e:
                    log.error("재로그인 실패: %s", e)
                    send_telegram(f"❌ 코레일 재로그인 실패\n{e}\n모니터링을 중단합니다.")
                    break

        except KorailError as e:
            consecutive_errors += 1
            log.warning("API 오류 (%d회 연속): %s", consecutive_errors, e)
            if consecutive_errors >= 5:
                send_telegram(f"⚠️ 반복 오류로 모니터링 중단\n{e}")
                break

        except KeyboardInterrupt:
            log.info("사용자가 모니터링을 중단했습니다.")
            send_telegram("⛔ 코레일 취소표 모니터링 종료")
            break

        time.sleep(CHECK_INTERVAL)


if __name__ == "__main__":
    main()
