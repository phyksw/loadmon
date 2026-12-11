차트 사진을 넣는 곳 (차트 자동 인식만 따로 쓸 때)

전체 흐름 (python -m lensrestore run) 은 차트를 설계로 가상 촬영하므로 이 폴더가 필요 없습니다.
실제로 찍은 차트 사진에서 차트 종류와 표적 자리만 찾아볼 때 씁니다. 그 결과를 렌즈 학습에 넣는 길은 아직 없습니다.

넣을 것
- 같은 카메라로 찍은 차트 사진 (한 번에 여러 장 가능). 형식: TIFF, PNG (8비트, 16비트), .npy
  값은 빛의 세기에 비례하는 선형 값이 맞습니다 (RAW 를 감마 없이 내보낸 것).
  16비트 값을 살리려면 흑백 (한 채널) 16비트 TIFF 나 .npy 로 넣으십시오. 색 16비트 TIFF 와 PNG 는 지금 8비트로 줄어 읽힙니다.
  보통의 8비트 사진도 읽지만, 실제로 찍은 사진으로는 아직 시험하지 않았습니다.
- (있으면) 무늬 없는 흰 면을 같은 카메라로 고르게 비춰 찍은 사진 한 장 (주변 밝기 보정용, 없어도 됨)
- 사진 이름은 자유롭게. 이름이 같은 사진은 다른 폴더에 둬도 결과 이름이 겹치지 않게 처리합니다.

실행 (프로그램 폴더에서)
  python -m lensrestore chartfind jobs/pair_01/chart_photos/사진1.tif jobs/pair_01/chart_photos/사진2.tif --flat jobs/pair_01/chart_photos/흰면.tif --out jobs/pair_01/chart_find --bin 4
  (jobs/pair_01 은 이 작업 폴더)

- --bin 4: 4000 x 3000 사진을 가로세로 4칸씩 평균해 1000 x 750 로 줄인 뒤 찾고, 결과의 측정 자리 (rois 의 x_native, y_native) 는 원래 해상도 화소로 적습니다 (표적 위치와 이동, 맞춤 오차는 줄인 사진의 화소).
  인식은 이 크기로 시험했습니다. 이미 1/4 로 줄인 사진이면 --bin 대신 --native-scale 4 를 붙입니다.
- 결과: 사진마다 이름.chart.json (차트 종류, 표적마다 자리와 번호) 과 확인 그림 이름.chart.png (초록 = 찾은 표적)
- 주의 표시 (low_match, ambiguous_repeat, ambiguous_chart) 가 나오면 templates/README.md 의 6절을 보십시오.
  90° 단위로 돌려 찍었으면 --any-turn, 더 넓은 회전을 찾으려면 --roll-max 30 처럼 각도를 줍니다 (기본 12).

새 차트를 쓰려면: 차트 도면 (인쇄 원본을 PNG 로 내보낸 것, 차트의 유효 영역만) 한 장으로 차트 설명 파일을 이 폴더에 만듭니다.
  python -m lensrestore.chartfind.learn_chart 새차트.png --id my_chart --out jobs/pair_01/chart_photos/my_chart.json
그다음 chartfind 에 --charts jobs/pair_01/chart_photos/my_chart.json 을 붙입니다
(--charts 에는 설명 파일 하나, 또는 설명 파일을 모은 폴더 하나를 줍니다. 프로그램의 charts 폴더에 두면 그 뒤의 모든 인식에 섞입니다).

이 README.txt 는 지워도 됩니다.
