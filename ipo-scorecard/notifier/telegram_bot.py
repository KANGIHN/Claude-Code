"""
notifier/telegram_bot.py — 텔레그램 알림 모듈

역할:
  - 스마트폰으로 실시간 알림 발송
  - 신규 IPO 감지 / 스코어 리포트 / 오류 알림 지원
  - 비동기(async) telegram 라이브러리를 동기 방식으로 래핑

설정 방법:
  1. 텔레그램에서 @BotFather → /newbot → 봇 토큰 획득
  2. 생성한 봇에게 아무 메시지 전송
  3. https://api.telegram.org/bot{TOKEN}/getUpdates 에서 chat_id 확인
  4. .env 파일에 TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID 설정

주요 함수:
  - send_message()         : 텍스트 메시지 발송
  - send_new_ipo_alert()   : 신규 IPO 공시 감지 알림
  - send_score_report()    : 스코어카드 리포트 발송
  - send_error_alert()     : 오류/경고 알림
  - send_daily_summary()   : 일일 요약 리포트
"""

import asyncio
import logging
from typing import Optional

from config import TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID

logger = logging.getLogger(__name__)


class TelegramNotifier:
    """텔레그램 봇 알림 클래스."""

    def __init__(
        self,
        token: str = TELEGRAM_BOT_TOKEN,
        chat_id: str = TELEGRAM_CHAT_ID,
    ):
        self.token   = token
        self.chat_id = chat_id
        self._enabled = bool(token and chat_id)

        if not self._enabled:
            logger.warning(
                "텔레그램 미설정 — 알림 비활성화. .env에 BOT_TOKEN, CHAT_ID를 설정하세요."
            )

    def _send(self, text: str, parse_mode: str = "HTML") -> bool:
        """
        텔레그램 Bot API를 호출해 메시지를 발송합니다.
        python-telegram-bot의 비동기 인터페이스를 동기적으로 실행합니다.

        Args:
            text:       발송할 메시지 (HTML 태그 사용 가능)
            parse_mode: "HTML" 또는 "Markdown"

        Returns:
            발송 성공 여부
        """
        if not self._enabled:
            logger.debug("텔레그램 비활성화 — 메시지 출력만: %s", text[:50])
            return False

        async def _async_send():
            try:
                from telegram import Bot
                bot = Bot(token=self.token)
                # 메시지 4096자 제한 — 초과 시 분할
                chunks = [text[i:i+4000] for i in range(0, len(text), 4000)]
                for chunk in chunks:
                    await bot.send_message(
                        chat_id=self.chat_id,
                        text=chunk,
                        parse_mode=parse_mode,
                    )
                return True
            except Exception as e:
                logger.error("텔레그램 발송 실패: %s", e)
                return False

        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                # 이미 실행 중인 루프가 있는 경우 (Jupyter 등)
                import concurrent.futures
                with concurrent.futures.ThreadPoolExecutor() as pool:
                    future = pool.submit(asyncio.run, _async_send())
                    return future.result()
            else:
                return loop.run_until_complete(_async_send())
        except Exception as e:
            logger.error("텔레그램 전송 오류: %s", e)
            return False

    def send_message(self, text: str) -> bool:
        """
        일반 텍스트 메시지를 발송합니다.

        Args:
            text: 발송할 메시지 문자열

        Returns:
            발송 성공 여부
        """
        return self._send(text)

    def send_new_ipo_alert(self, filing: dict) -> bool:
        """
        신규 증권신고서 감지 시 알림을 발송합니다.

        Args:
            filing: DARTCollector.get_ipo_filings()의 항목 dict

        Returns:
            발송 성공 여부
        """
        corp_name = filing.get("corp_name", "알 수 없음")
        rcept_dt  = filing.get("rcept_dt", "")
        rcept_no  = filing.get("rcept_no", "")
        report_nm = filing.get("report_nm", "")

        # 날짜 포맷 변환 (YYYYMMDD → YYYY-MM-DD)
        if len(rcept_dt) == 8:
            rcept_dt = f"{rcept_dt[:4]}-{rcept_dt[4:6]}-{rcept_dt[6:]}"

        dart_url = f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={rcept_no}"

        text = (
            f"[신규 IPO 공시 감지]\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"종목: {corp_name}\n"
            f"공시일: {rcept_dt}\n"
            f"제목: {report_nm}\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"수요예측 결과 공시 후 스코어가 자동 계산됩니다.\n"
            f"DART 원문: {dart_url}"
        )

        logger.info("신규 IPO 알림 발송: %s", corp_name)
        return self._send(text, parse_mode="HTML")

    def send_score_report(
        self,
        report_text: str,
        corp_name: str,
        total_score: float,
        decision: str,
    ) -> bool:
        """
        스코어카드 리포트를 발송합니다.

        Args:
            report_text:  ScorecardEngine.generate_report()의 결과
            corp_name:    회사명
            total_score:  총점
            decision:     투자 판단 문구

        Returns:
            발송 성공 여부
        """
        # 총점에 따른 강조 표시
        if total_score >= 80:
            header = f"[IPO 스코어: 적극 참여 권장]"
        elif total_score >= 60:
            header = f"[IPO 스코어: 균등 청약 검토]"
        else:
            header = f"[IPO 스코어: 패스 권장]"

        text = f"{header}\n\n<pre>{report_text}</pre>"
        logger.info("스코어 리포트 발송: %s (%.1f점)", corp_name, total_score)
        return self._send(text, parse_mode="HTML")

    def send_error_alert(self, error_msg: str, context: str = "") -> bool:
        """
        오류 발생 시 알림을 발송합니다.

        Args:
            error_msg: 오류 메시지
            context:   오류 발생 맥락 (함수명, 종목명 등)

        Returns:
            발송 성공 여부
        """
        text = (
            f"[IPO 스코어카드 오류]\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
        )
        if context:
            text += f"위치: {context}\n"
        text += f"내용: {error_msg}"

        logger.error("오류 알림 발송: %s", error_msg)
        return self._send(text)

    def send_daily_summary(
        self,
        upcoming_ipos: list[dict],
        market_context: dict,
    ) -> bool:
        """
        매일 저녁 실행되는 일일 요약 리포트를 발송합니다.
        향후 7일 내 상장 예정 종목과 시장 현황을 포함합니다.

        Args:
            upcoming_ipos:  get_upcoming_ipos() 결과
            market_context: get_market_context() 결과

        Returns:
            발송 성공 여부
        """
        today = market_context.get("date", "")
        kosdaq_chg  = market_context.get("kosdaq_change_pct") or 0
        kosdaq_mom  = market_context.get("kosdaq_5d_momentum") or 0

        lines = [
            f"[일일 IPO 현황 | {today}]",
            f"━━━━━━━━━━━━━━━━━━━━",
            f"KOSDAQ: {kosdaq_chg:+.2f}%  (5일 모멘텀 {kosdaq_mom:+.2f}%)",
            f"━━━━━━━━━━━━━━━━━━━━",
        ]

        if not upcoming_ipos:
            lines.append("향후 7일 내 상장 예정 종목 없음")
        else:
            lines.append(f"향후 7일 내 상장 예정 ({len(upcoming_ipos)}건):")
            for ipo in upcoming_ipos:
                score_str = ""
                if ipo.get("total_score"):
                    score_str = f" | {ipo['total_score']:.0f}점"
                listing_date = ipo.get("listing_date", "-")
                corp_name    = ipo.get("corp_name", "-")
                market       = ipo.get("market", "-")
                lines.append(f"  - {listing_date}: {corp_name} ({market}){score_str}")

        text = "\n".join(lines)
        logger.info("일일 요약 발송: 예정 종목 %d건", len(upcoming_ipos))
        return self._send(text)

    def send_listing_result(
        self, corp_name: str, offer_price: int,
        open_price: int, close_price: int,
        predicted_score: Optional[float] = None,
    ) -> bool:
        """
        상장일 실제 결과를 기록 후 알림으로 발송합니다.

        Args:
            corp_name:       종목명
            offer_price:     공모가
            open_price:      시초가
            close_price:     종가
            predicted_score: 예측 스코어 (있을 경우 표시)

        Returns:
            발송 성공 여부
        """
        open_ret  = (open_price  / offer_price - 1) * 100
        close_ret = (close_price / offer_price - 1) * 100

        lines = [
            f"[상장 결과: {corp_name}]",
            f"━━━━━━━━━━━━━━━━━━━━",
            f"공모가: {offer_price:,}원",
            f"시초가: {open_price:,}원  ({open_ret:+.1f}%)",
            f"종가:   {close_price:,}원  ({close_ret:+.1f}%)",
        ]
        if predicted_score is not None:
            lines.append(f"예측 스코어: {predicted_score:.1f}점")

        text = "\n".join(lines)
        return self._send(text)
