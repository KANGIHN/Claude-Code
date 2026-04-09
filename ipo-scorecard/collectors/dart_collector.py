"""
collectors/dart_collector.py — DART OpenAPI 클라이언트

역할:
  - 금감원 DART OpenAPI를 통해 증권신고서 목록 수집
  - 신규 공시 및 정정 공시(수요예측 결과 포함) 탐지
  - 공시 원문(zip) 다운로드 및 HTML 추출

주요 함수:
  - get_ipo_filings()         : 최근 N일 내 증권신고서 목록 조회
  - get_amended_filings()     : 특정 기업의 정정 신고서 목록 조회
  - download_document()       : 공시 원문 zip 다운로드 → HTML 반환
  - check_new_filings()       : 신규 공시 감지 후 처리 트리거

DART API 문서: https://opendart.fss.or.kr/guide/detail.do?apiGrpCd=DS001
API 키 발급:   https://opendart.fss.or.kr → 인증키 신청/관리 (무료)
"""

import io
import zipfile
import logging
import time
from datetime import date, timedelta
from typing import Optional

import requests

from config import DART_API_KEY, DART_BASE_URL, DART_FILING_TYPES

logger = logging.getLogger(__name__)

# DART API 요청 간격 (초) — 과도한 호출 방지
REQUEST_INTERVAL = 0.5


class DARTCollector:
    """DART OpenAPI 클라이언트 클래스."""

    def __init__(self, api_key: str = DART_API_KEY):
        if not api_key:
            raise ValueError(
                "DART_API_KEY가 설정되지 않았습니다.\n"
                "발급: https://opendart.fss.or.kr → 인증키 신청/관리"
            )
        self.api_key = api_key
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": "IPO-Scorecard/1.0"})

    def _get(self, endpoint: str, params: dict, timeout: int = 10) -> dict:
        """
        DART API GET 요청 공통 함수.
        rate limiting과 에러 처리를 포함합니다.
        """
        params["crtfc_key"] = self.api_key
        url = f"{DART_BASE_URL}/{endpoint}"

        for attempt in range(3):  # 최대 3회 재시도
            try:
                resp = self.session.get(url, params=params, timeout=timeout)
                resp.raise_for_status()
                time.sleep(REQUEST_INTERVAL)
                return resp.json()
            except requests.exceptions.Timeout:
                logger.warning("DART API 타임아웃 (시도 %d/3): %s", attempt + 1, endpoint)
                time.sleep(2 ** attempt)
            except requests.exceptions.HTTPError as e:
                logger.error("DART API HTTP 오류: %s", e)
                raise
        raise RuntimeError(f"DART API 요청 실패: {endpoint}")

    def get_ipo_filings(self, days_back: int = 30) -> list[dict]:
        """
        최근 N일 내 신규 증권신고서(주식) 목록을 조회합니다.

        Args:
            days_back: 조회 기간 (기본 30일)

        Returns:
            공시 정보 dict 리스트. 주요 키:
            - rcept_no   : 접수번호 (원문 다운로드에 사용)
            - corp_name  : 회사명
            - corp_code  : DART 고유번호
            - rcept_dt   : 접수일자 (YYYYMMDD)
            - report_nm  : 공시 제목
        """
        end_date   = date.today()
        start_date = end_date - timedelta(days=days_back)
        pblntf_ty, pblntf_detail_ty = DART_FILING_TYPES["증권신고서_주식"]

        params = {
            "bgn_de":          start_date.strftime("%Y%m%d"),
            "end_de":          end_date.strftime("%Y%m%d"),
            "pblntf_ty":       pblntf_ty,
            "pblntf_detail_ty": pblntf_detail_ty,
            "page_count":      40,
        }

        data = self._get("list.json", params)
        status = data.get("status", "")

        if status == "000":
            filings = data.get("list", [])
            logger.info("증권신고서 %d건 조회 완료 (최근 %d일)", len(filings), days_back)
            return filings
        elif status == "013":
            logger.info("해당 기간 증권신고서 없음")
            return []
        else:
            logger.error("DART API 오류 [%s]: %s", status, data.get("message"))
            return []

    def get_amended_filings(self, corp_code: str, days_back: int = 60) -> list[dict]:
        """
        특정 기업의 정정 증권신고서 목록을 조회합니다.
        수요예측 종료 후 제출되는 정정 신고서에 기관 경쟁률/확약 비율이 포함됩니다.

        Args:
            corp_code: DART 기업 고유번호
            days_back: 조회 기간

        Returns:
            정정 공시 리스트 (최신순)
        """
        end_date   = date.today()
        start_date = end_date - timedelta(days=days_back)
        pblntf_ty, pblntf_detail_ty = DART_FILING_TYPES["증권신고서_정정"]

        params = {
            "corp_code":       corp_code,
            "bgn_de":          start_date.strftime("%Y%m%d"),
            "end_de":          end_date.strftime("%Y%m%d"),
            "pblntf_ty":       pblntf_ty,
            "pblntf_detail_ty": pblntf_detail_ty,
        }

        data = self._get("list.json", params)
        filings = data.get("list", []) if data.get("status") == "000" else []
        logger.info("%s 정정 신고서 %d건 조회", corp_code, len(filings))
        return filings

    def download_document(self, rcept_no: str) -> list[dict]:
        """
        DART 공시 원문을 zip 형태로 다운로드한 후 HTML 파일 목록을 반환합니다.

        DART는 /api/document.xml 엔드포인트에서 zip 파일을 제공합니다.
        zip 내부에는 여러 HTML/XML 파일이 있으며, 가장 큰 HTML 파일이
        본문에 해당합니다.

        Args:
            rcept_no: 공시 접수번호

        Returns:
            [{"filename": str, "content": str}, ...] 형태의 리스트
            content는 HTML 문자열
        """
        url = f"{DART_BASE_URL}/document.xml"
        params = {"crtfc_key": self.api_key, "rcept_no": rcept_no}

        try:
            resp = self.session.get(url, params=params, timeout=30)
            resp.raise_for_status()
            time.sleep(REQUEST_INTERVAL)
        except requests.exceptions.RequestException as e:
            logger.error("문서 다운로드 실패 (rcept_no=%s): %s", rcept_no, e)
            return []

        # zip 파일 파싱
        try:
            zip_buffer = io.BytesIO(resp.content)
            with zipfile.ZipFile(zip_buffer) as zf:
                html_files = []
                for name in zf.namelist():
                    if name.lower().endswith((".html", ".htm")):
                        raw = zf.read(name)
                        # 인코딩 감지: EUC-KR 또는 UTF-8
                        for encoding in ("utf-8", "euc-kr", "cp949"):
                            try:
                                content = raw.decode(encoding)
                                break
                            except UnicodeDecodeError:
                                continue
                        else:
                            content = raw.decode("utf-8", errors="replace")

                        html_files.append({
                            "filename": name,
                            "content":  content,
                            "size":     len(content),
                        })

                # 파일 크기 내림차순 정렬 → 본문 파일이 가장 큰 경우가 많음
                html_files.sort(key=lambda x: x["size"], reverse=True)
                logger.debug("문서 다운로드: rcept_no=%s, HTML 파일 %d개", rcept_no, len(html_files))
                return html_files

        except zipfile.BadZipFile:
            logger.error("유효하지 않은 zip 파일: rcept_no=%s", rcept_no)
            return []

    def get_corp_info(self, corp_code: str) -> Optional[dict]:
        """
        기업 기본 정보를 조회합니다. (업종, 법인 구분 등)

        Args:
            corp_code: DART 기업 고유번호

        Returns:
            기업 정보 dict 또는 None
        """
        data = self._get("company.json", {"corp_code": corp_code})
        if data.get("status") == "000":
            return data
        return None

    def check_new_filings(self, known_rcept_nos: set[str]) -> list[dict]:
        """
        오늘 접수된 신규 증권신고서 중 아직 처리되지 않은 것을 반환합니다.

        Args:
            known_rcept_nos: 이미 DB에 저장된 접수번호 집합

        Returns:
            신규 공시 dict 리스트
        """
        today_filings = self.get_ipo_filings(days_back=1)
        new_filings = [
            f for f in today_filings
            if f["rcept_no"] not in known_rcept_nos
        ]
        if new_filings:
            logger.info("신규 증권신고서 %d건 감지", len(new_filings))
        return new_filings
