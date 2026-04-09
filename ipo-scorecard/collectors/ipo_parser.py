"""
collectors/ipo_parser.py — DART 증권신고서 HTML 파싱 모듈

역할:
  - DART에서 다운로드한 증권신고서 HTML에서 핵심 수치를 추출
  - 기관 경쟁률, 의무보유 확약 비율, 유통 가능 물량 등 파싱
  - 문서 서식이 기업마다 다르므로 다중 패턴으로 폴백 처리

주요 함수:
  - parse_demand_forecast()  : 수요예측 섹션 파싱 (경쟁률, 확약비율)
  - parse_float_info()       : 유통 가능 물량 파싱
  - parse_offer_price_info() : 공모가 밴드 및 확정가 파싱
  - parse_full_document()    : 전체 문서를 파싱해 통합 dict 반환

파싱 전략:
  1순위: 테이블 셀 기반 정형 파싱 (BeautifulSoup)
  2순위: 정규표현식으로 본문 직접 탐색 (폴백)
  모든 필드에 None 반환 가능 — 상위에서 로그 후 계속 진행

주의: 증권신고서 HTML은 기업마다 구조가 다릅니다.
  최초 운영 시 10~20개 종목의 파싱 결과를 수동으로 검증하고
  패턴을 지속 보완하는 것을 권장합니다.
"""

import re
import logging
from typing import Optional

from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)


class IPOParser:
    """DART 증권신고서 파싱 클래스."""

    # ── 정규표현식 패턴 ───────────────────────────────────────
    # 숫자 추출 공통: 콤마 포함 정수/소수
    _NUM = r"[\d,]+\.?\d*"

    PATTERNS = {
        # 기관 경쟁률: "경쟁률" 근처에서 "숫자 : 1" 패턴 탐색
        "institutional_competition": [
            rf"(?:기관.*?경쟁률|수요예측.*?경쟁률)[^\d]*({_NUM})\s*(?::|\s*대\s*)\s*1",
            rf"경쟁률[^\d]*({_NUM})[^\d]*1(?!\d)",
        ],

        # 의무보유 확약 비율
        "lockup_ratio": [
            rf"(?:확약|의무보유)[^\d]*({_NUM})\s*%",
            rf"확약\s*(?:비율|물량)[^\d]*({_NUM})\s*%",
            rf"의무보유\s*확약[^%]*?({_NUM})\s*%",
        ],

        # 의무보유 확약 주식수
        "lockup_shares": [
            rf"(?:확약|의무보유)\s*(?:주식수|수량)[^\d]*({_NUM})\s*주",
            rf"확약\s*물량[^\d]*({_NUM})\s*주",
        ],

        # 일반 청약 경쟁률
        "general_competition": [
            rf"일반\s*(?:공모|청약)\s*경쟁률[^\d]*({_NUM})\s*(?::|\s*대\s*)\s*1",
            rf"청약\s*경쟁률[^\d]*({_NUM})\s*(?::|\s*대\s*)\s*1",
        ],

        # 청약 증거금 (억원 또는 조원)
        "subscription_amount": [
            rf"청약\s*증거금[^\d]*({_NUM})\s*(?:억|억원)",
            rf"증거금\s*합계[^\d]*({_NUM})\s*(?:억|억원)",
        ],

        # 공모가 밴드 하단
        "offer_price_band_low": [
            rf"(?:희망\s*)?공모가\s*(?:밴드|범위)[^\d]*({_NUM})\s*원\s*~",
            rf"(?:하단|최저)[^\d]*({_NUM})\s*원",
        ],

        # 공모가 밴드 상단
        "offer_price_band_high": [
            rf"~\s*({_NUM})\s*원[^\d]*(?:상단|최고|까지|이하)",
            rf"(?:상단|최고)[^\d]*({_NUM})\s*원",
        ],

        # 확정 공모가
        "offer_price": [
            rf"(?:확정|최종)\s*공모가(?:격)?[^\d]*({_NUM})\s*원",
            rf"공모가(?:격)?\s*(?:는|은|:)[^\d]*({_NUM})\s*원",
        ],

        # 상장 주식 총수
        "total_listing_shares": [
            rf"상장\s*(?:예정|후)\s*주식\s*수[^\d]*({_NUM})\s*주",
            rf"총\s*상장\s*주식수[^\d]*({_NUM})\s*주",
        ],
    }

    def _parse_number(self, raw: str) -> Optional[float]:
        """콤마 포함 숫자 문자열을 float으로 변환합니다."""
        try:
            return float(raw.replace(",", ""))
        except (ValueError, AttributeError):
            return None

    def _search_patterns(
        self, text: str, patterns: list[str]
    ) -> Optional[float]:
        """
        텍스트에서 패턴 리스트를 순서대로 시도해 첫 번째 매칭값을 반환합니다.
        모두 실패하면 None을 반환합니다.
        """
        for pattern in patterns:
            match = re.search(pattern, text, re.IGNORECASE | re.DOTALL)
            if match:
                return self._parse_number(match.group(1))
        return None

    def _extract_tables(self, soup: BeautifulSoup) -> list[list[str]]:
        """HTML에서 모든 테이블을 추출해 [[셀값, ...], ...] 형태로 반환합니다."""
        tables = []
        for table in soup.find_all("table"):
            rows = []
            for tr in table.find_all("tr"):
                cells = [td.get_text(strip=True) for td in tr.find_all(["td", "th"])]
                if cells:
                    rows.append(cells)
            if rows:
                tables.append(rows)
        return tables

    def _search_in_tables(
        self, tables: list[list[str]], key_pattern: str, value_col_offset: int = 1
    ) -> Optional[str]:
        """
        테이블 셀에서 key_pattern에 매칭되는 셀의 인접 셀 값을 반환합니다.

        Args:
            tables:           _extract_tables() 결과
            key_pattern:      검색할 키 패턴 (정규표현식)
            value_col_offset: 키 셀에서 값 셀까지의 열 간격 (기본 1)

        Returns:
            값 문자열 또는 None
        """
        compiled = re.compile(key_pattern, re.IGNORECASE)
        for table in tables:
            for row in table:
                for i, cell in enumerate(row):
                    if compiled.search(cell):
                        value_idx = i + value_col_offset
                        if value_idx < len(row) and row[value_idx].strip():
                            return row[value_idx].strip()
        return None

    def parse_demand_forecast(self, html_content: str) -> dict:
        """
        HTML에서 수요예측 관련 데이터를 파싱합니다.

        Returns:
            {
                "institutional_competition": float | None,  # 기관 경쟁률
                "lockup_ratio":              float | None,  # 확약 비율 (%)
                "lockup_shares":             float | None,  # 확약 주식수
                "general_competition":       float | None,  # 일반 청약 경쟁률
                "subscription_amount":       float | None,  # 청약 증거금 (억원)
            }
        """
        soup = BeautifulSoup(html_content, "lxml")
        text = soup.get_text(separator=" ", strip=True)
        tables = self._extract_tables(soup)

        result = {}

        # 기관 경쟁률
        result["institutional_competition"] = (
            self._search_patterns(text, self.PATTERNS["institutional_competition"])
        )

        # 확약 비율 — 테이블 우선, 폴백으로 본문 탐색
        raw_lockup = self._search_in_tables(tables, r"확약\s*비율|의무보유\s*확약")
        if raw_lockup:
            match = re.search(r"([\d.]+)", raw_lockup)
            result["lockup_ratio"] = float(match.group(1)) if match else None
        else:
            result["lockup_ratio"] = self._search_patterns(
                text, self.PATTERNS["lockup_ratio"]
            )

        # 확약 주식수
        result["lockup_shares"] = self._search_patterns(
            text, self.PATTERNS["lockup_shares"]
        )

        # 일반 청약 경쟁률
        result["general_competition"] = self._search_patterns(
            text, self.PATTERNS["general_competition"]
        )

        # 청약 증거금
        result["subscription_amount"] = self._search_patterns(
            text, self.PATTERNS["subscription_amount"]
        )

        # 파싱 결과 로그
        found = {k: v for k, v in result.items() if v is not None}
        missing = [k for k, v in result.items() if v is None]
        logger.debug("수요예측 파싱 완료: 성공=%s, 실패=%s", list(found.keys()), missing)

        return result

    def parse_float_info(self, html_content: str, total_listing_shares: Optional[int] = None) -> dict:
        """
        상장 직후 유통 가능 물량 정보를 파싱합니다.

        유통 가능 물량 = 총 상장 주식수 - 보호예수(lockup) 주식수
        float_ratio = 유통 가능 주식수 / 총 상장 주식수 * 100

        Args:
            html_content:         HTML 문자열
            total_listing_shares: 총 상장 주식수 (이미 알고 있으면 입력)

        Returns:
            {
                "float_shares":          float | None,  # 유통 가능 주식수
                "float_ratio":           float | None,  # 유통 가능 비율 (%)
                "total_listing_shares":  float | None,  # 총 상장 주식수
            }
        """
        soup = BeautifulSoup(html_content, "lxml")
        text = soup.get_text(separator=" ", strip=True)
        tables = self._extract_tables(soup)

        result = {
            "float_shares": None,
            "float_ratio": None,
            "total_listing_shares": total_listing_shares,
        }

        # 유통 가능 주식수 (직접 기재 패턴)
        float_patterns = [
            rf"유통\s*가능\s*(?:주식)?수[^\d]*({self._NUM})\s*주",
            rf"상장\s*직후\s*유통[^\d]*({self._NUM})\s*주",
        ]
        result["float_shares"] = self._search_patterns(text, float_patterns)

        # 유통 비율 직접 기재 패턴
        ratio_patterns = [
            rf"유통\s*(?:가능)?\s*(?:주식)?\s*비율[^\d]*({self._NUM})\s*%",
            rf"유통\s*가능\s*물량[^\d]*({self._NUM})\s*%",
        ]
        result["float_ratio"] = self._search_patterns(text, ratio_patterns)

        # 총 상장 주식수 (없으면 파싱)
        if result["total_listing_shares"] is None:
            result["total_listing_shares"] = self._search_patterns(
                text, self.PATTERNS["total_listing_shares"]
            )

        # float_ratio 계산 (직접 기재 없을 경우)
        if (result["float_ratio"] is None
                and result["float_shares"]
                and result["total_listing_shares"]):
            result["float_ratio"] = (
                result["float_shares"] / result["total_listing_shares"] * 100
            )

        return result

    def parse_offer_price_info(self, html_content: str) -> dict:
        """
        공모가 관련 정보(밴드, 확정가, 공모가 위치)를 파싱합니다.

        Returns:
            {
                "offer_price":           float | None,  # 확정 공모가
                "offer_price_band_low":  float | None,  # 밴드 하단
                "offer_price_band_high": float | None,  # 밴드 상단
                "offer_price_position":  float | None,  # 위치 (0.0~1.0+)
            }
        """
        soup = BeautifulSoup(html_content, "lxml")
        text = soup.get_text(separator=" ", strip=True)

        result = {
            "offer_price":           self._search_patterns(text, self.PATTERNS["offer_price"]),
            "offer_price_band_low":  self._search_patterns(text, self.PATTERNS["offer_price_band_low"]),
            "offer_price_band_high": self._search_patterns(text, self.PATTERNS["offer_price_band_high"]),
            "offer_price_position":  None,
        }

        # offer_price_position 계산
        p  = result["offer_price"]
        lo = result["offer_price_band_low"]
        hi = result["offer_price_band_high"]
        if p and lo and hi and hi != lo:
            result["offer_price_position"] = round((p - lo) / (hi - lo), 3)

        return result

    def parse_full_document(self, html_files: list[dict]) -> dict:
        """
        DARTCollector.download_document()의 결과를 받아
        전체 공시 문서에서 IPO 핵심 데이터를 추출합니다.

        파싱 전략:
          - 여러 HTML 파일을 순서대로 시도
          - 각 필드가 채워질 때까지 다음 파일로 진행

        Args:
            html_files: [{"filename": str, "content": str}, ...]

        Returns:
            수요예측, 유통물량, 공모가 정보가 통합된 dict
        """
        # 결과 통합 dict 초기화
        merged = {
            "institutional_competition": None,
            "lockup_ratio":              None,
            "lockup_shares":             None,
            "general_competition":       None,
            "subscription_amount":       None,
            "float_shares":              None,
            "float_ratio":               None,
            "total_listing_shares":      None,
            "offer_price":               None,
            "offer_price_band_low":      None,
            "offer_price_band_high":     None,
            "offer_price_position":      None,
        }

        for file_info in html_files:
            html = file_info["content"]
            fname = file_info["filename"]

            # 각 파싱 결과를 merge (이미 채워진 필드는 덮어쓰지 않음)
            df_result = self.parse_demand_forecast(html)
            fl_result = self.parse_float_info(html, merged.get("total_listing_shares"))
            op_result = self.parse_offer_price_info(html)

            for section in [df_result, fl_result, op_result]:
                for key, val in section.items():
                    if val is not None and merged.get(key) is None:
                        merged[key] = val

            # 모든 핵심 필드가 채워지면 조기 종료
            critical_fields = ["institutional_competition", "lockup_ratio", "float_ratio"]
            if all(merged.get(f) is not None for f in critical_fields):
                logger.info("파싱 완료 (파일: %s)", fname)
                break

        # 최종 결과 요약 로그
        filled = sum(1 for v in merged.values() if v is not None)
        logger.info("파싱 결과: %d/%d 필드 수집 완료", filled, len(merged))

        return merged
