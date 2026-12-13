# CS Image Macro source

PySide6 + OpenCV + ADB 기반 이미지 매크로 프로그램 소스입니다.
UI는 `image_macro/ui/main_window.ui`로 분리되어 있어 Qt Designer/Qt Creator에서 수정할 수 있습니다.

## 현재 반영된 주요 사항

- 프로그램 이름: `CS Image Macro`
- 256x256 투명 아이콘 적용 (`assets/cs_image_macro.png`, `.ico`)
- 실행 시 UI가 허용하는 최소 사용 가능 크기로 시작
- 메인 / 우선 감지 / 액션 UI 및 폴더 구조
- 부분 이미지 캡처, 이미지별 ROI, 유사도
- 메인/우선 감지 이동, 중복 이름 자동 보정 및 한글 파일/폴더 경로 지원
- 성공/실패 후 처리 및 각각의 대상 이미지 지정
- 이미지 인식 실패 시 재시도 간격/최대 재시도 설정
- 활성화/비활성화 액션
- 앱플레이어/ADB 설정
- `.imacro` 프로젝트 저장 및 관련 이미지 파일 관리

## 개발 실행

```bash
pip install -r requirements.txt
python main.py
```

## ADB

`ADB 설정`에서 adb 실행 파일을 직접 지정하거나, `tools/adb/` 폴더에 Android platform-tools의 `adb.exe`, `AdbWinApi.dll`, `AdbWinUsbApi.dll`을 배치할 수 있습니다. 이 세 파일은 라이선스상 이 저장소에는 포함하지 않으므로(`.gitignore`로 제외됨), 필요하면 [Android SDK Platform-Tools](https://developer.android.com/tools/releases/platform-tools)에서 받아 직접 넣어주세요.

프로그램은 자동 모드에서 실행 파일(exe)과 같은 폴더의 `tools/adb/adb.exe`를 가장 먼저 찾고, 그다음 실행 중인 앱플레이어 설치 경로, PATH 순으로 탐색합니다.

## 완전 독립 실행형 EXE 빌드 (PyInstaller)

Python이나 pip 설치 없이 더블클릭만으로 실행되는 단일 `.exe`를 만드는 방법입니다. **Windows에서** 빌드해야 Windows용 exe가 나옵니다(다른 OS에서 크로스 빌드 불가).

```bash
# 1) 가상환경 권장
python -m venv .venv
.venv\Scripts\activate

# 2) 런타임 + 빌드 의존성 설치
pip install -r requirements.txt -r requirements-dev.txt

# 3) 저장소에 포함된 스펙 파일로 빌드
pyinstaller CS_Image_Macro.spec
```

빌드가 끝나면 `dist/CS_Image_Macro.exe` 하나로 실행됩니다. `CS_Image_Macro.spec`이 다음을 모두 exe 안에 포함시키기 때문에, 이 파일 외에 추가로 받거나 설치할 것이 없습니다:

- Python 인터프리터 자체
- PySide6 (Qt 플러그인 포함) / OpenCV / NumPy / pure-python-adb
- `assets/` (아이콘, 트레이 이미지)
- `image_macro/ui/main_window.ui` (실행 시 동적으로 로드되는 UI 정의 파일)

**ADB는 exe 안에 포함되지 않습니다** (위 ADB 섹션 참고). 배포 시 실제 안드로이드 기기/에뮬레이터 제어까지 추가 설치 없이 되게 하려면, `dist/CS_Image_Macro.exe` 옆에 `tools/adb/adb.exe`, `AdbWinApi.dll`, `AdbWinUsbApi.dll`을 넣어서 같이 배포하면 됩니다(exe가 자기 폴더 기준으로 자동 탐색).

### 문제 해결

- **PySide6 창이 안 뜨거나 플러그인 오류**: 스펙 파일이 `collect_all("PySide6")`로 Qt 플러그인을 통째로 넣도록 되어 있어 보통은 문제없지만, 그래도 안 되면 `pip install --upgrade pyinstaller`로 최신 버전을 써보세요.
- **exe 용량이 큼**: OpenCV + PySide6를 통째로 담기 때문에 200~400MB대는 정상입니다. UPX가 설치돼 있으면(`choco install upx` 등) 스펙의 `upx=True` 설정이 자동으로 압축합니다.
- **백신이 오탐**: PyInstaller onefile exe는 자체 압축 실행 방식 때문에 일부 백신이 오탐하는 경우가 있습니다. 코드 서명이 아니라면 배포 시 안내가 필요할 수 있습니다.

## GitHub Actions로 자동 빌드

이 저장소에는 `.github/workflows/build-windows.yml`이 포함되어 있어, GitHub에 푸시만 하면 GitHub가 제공하는 Windows 러너에서 자동으로 exe를 빌드해줍니다 (로컬에 Windows가 없어도 됨):

- `main` 브랜치에 푸시하거나 PR을 열면: 빌드만 수행하고 **Actions → 해당 실행 → Artifacts**에서 `CS_Image_Macro-windows.zip`을 내려받을 수 있습니다.
- `v1.0.0` 같은 태그를 푸시하면: 빌드 후 자동으로 **GitHub Release**를 만들고 exe를 첨부합니다.

```bash
git tag v1.0.0
git push origin v1.0.0
```
