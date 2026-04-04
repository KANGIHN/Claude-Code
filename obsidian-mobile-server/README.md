# Obsidian Mobile Manager

모바일 브라우저에서 Obsidian vault의 파일과 폴더를 관리하는 웹 서버입니다.

## 기능

- 폴더 탐색 (브레드크럼 네비게이션)
- 마크다운 파일 읽기 / 편집 / 저장
- 파일 / 폴더 생성
- 파일 / 폴더 이름 변경
- 파일 / 폴더 삭제
- 마크다운 미리보기 (Obsidian [[wikilink]] 포함)
- 모바일 최적화 UI (다크 테마)

## 실행 방법

### 기본 실행 (~/obsidian-vault 디렉터리 사용)
```bash
cd obsidian-mobile-server
node server.js
```

### Vault 경로 지정
```bash
VAULT_PATH=/path/to/your/obsidian/vault node server.js
```

### 포트 변경
```bash
PORT=8080 VAULT_PATH=/path/to/vault node server.js
```

## 모바일 접속

서버 실행 후 PC와 모바일이 같은 Wi-Fi에 연결되어 있을 때:

1. PC의 IP 주소 확인:
   - macOS/Linux: `ifconfig | grep "inet "`
   - Windows: `ipconfig`

2. 모바일 브라우저에서 접속:
   ```
   http://<PC_IP주소>:3000
   ```

## 보안 주의사항

- 로컬 네트워크 전용으로 사용하세요
- 외부 인터넷에 노출하지 마세요
- 필요 시 방화벽으로 포트를 제한하세요
