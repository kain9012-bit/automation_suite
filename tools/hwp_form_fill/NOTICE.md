# 한글 양식 채우기 — 가져온 코드와 참고한 자료

## 그대로 넣은 코드

| 이름 | 위치 | 라이선스 | 버전 |
|---|---|---|---|
| doc2mark `utils/number_format.py` (HaoLiangWen) | `hff_number_format.py` | MIT (`LICENSE-doc2mark.txt`) | 0.7.3 (PyPI) |

- 출처: https://github.com/luisleo526/doc2mark
- 엑셀 칸 값과 표시 형식으로 엑셀에 보이는 글자를 만든다. 고치지 않고 이름만 바꿔 넣었다(다른 도구의 모듈과 이름이 겹치지 않게).
- 한국어 엑셀에서만 쓰는 형식(요일 aaa·aaaa, [$-412], 오전/오후, G/표준, 기본 날짜 서식 14)은 `hff_table.py` 가 먼저 바꿔 넘긴다.

## 참고한 코드 (방식만 참고, 코드를 옮기지 않음)

| 이름 | 라이선스 | 참고한 것 |
|---|---|---|
| 한글(HWP) 서식 일괄 생성기 v0.4 (C:\work\hwp_batch_generator) | 자체 | 커서 자리에 {{항목}} 넣기, 모두 바꾸기로 채우기, 엑셀 항목 짝짓기(같은 뜻 묶음), 파일 이름 틀 |
| pyhwpx 1.7.2 (martiniifun) | MIT | 실행 중인 한글 찾기(ROT), 모두 바꾸기 설정·대화창 끄기(SetMessageBoxMode), PDF 저장 순서 |
| hwpapi 3.0.0 (JunDamin) | MIT | 실행 중인 한글 찾기(ROT) |
| jkf87/hwp-mcp | README 상 MIT | 모두 바꾸기가 성공해도 False 를 돌려주는 경우 처리 |
| JBEdu FORM `runtime.py` | 자체 | 실행 중인 한글 찾기(ROT) |
| 앱의 한글 파일 취합·한글→PDF 변환 | 자체 | 끼워 넣기(InsertFile 구역 유지), 인쇄 방식(모아 찍기) 되돌린 뒤 PDF 저장, 한글 꺼짐 확인 |
