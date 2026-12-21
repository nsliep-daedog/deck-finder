# Deck Generator

6시간마다 GitHub가 클래시 로얄 공식 API에서 전투 기록을 모아 덱 승률을 다시 계산합니다. PC는 꺼져 있어도 됩니다.

## 설정 (한 번만)

1. **API 키 만들기**: [developer.clashroyale.com](https://developer.clashroyale.com)에 가입하고 My Account > Create New Key. 허용 IP(Allowed IP Addresses)에 `45.79.218.79`를 넣습니다. RoyaleAPI가 개발자용으로 운영하는 [중계 서버](https://docs.royaleapi.com/proxy.html) 주소입니다.
2. **키 등록**: 이 저장소의 Settings > Secrets and variables > Actions > New repository secret
   - `CR_TOKEN`: 1에서 만든 키
   - `CR_TAG`: 내 플레이어 태그 (선택. 넣으면 '내 구간'이 표시됩니다)
3. **페이지 켜기**: Settings > Pages > Source를 **GitHub Actions**로 바꿉니다.
4. **첫 수집**: Actions > 덱 자료 갱신 > Run workflow. 끝나면 `https://아이디.github.io/저장소이름/`이 열립니다.
5. **아이폰**: 그 주소를 사파리로 열고 공유 > 홈 화면에 추가.

## 알아둘 점

- 화면 오른쪽 위 새로고침은 이미 모아 둔 최신 자료를 다시 불러옵니다. 바로 새로 모으려면 화면 맨 아래 링크로 GitHub에 로그인해 Run workflow를 누릅니다.
- 저장소에 60일 동안 변화가 없으면 GitHub가 자동 실행을 멈춥니다. Actions 화면에서 Enable workflow를 누르면 다시 돌아갑니다.
- 페이지 주소를 아는 사람은 누구나 볼 수 있습니다. API 키와 플레이어 태그는 공개되지 않지만, 태그를 등록하면 내 트로피 구간과 리그는 화면 자료에 표시됩니다.
- 카드 이름은 `names.json`에서 고칠 수 있습니다.
- PC에서만 쓰려면 `python collector.py --serve`를 실행합니다. 실행할 때마다 최신 자료를 받습니다.

This material is unofficial and is not endorsed by Supercell. For more information see [Supercell's Fan Content Policy](https://www.supercell.com/fan-content-policy).
