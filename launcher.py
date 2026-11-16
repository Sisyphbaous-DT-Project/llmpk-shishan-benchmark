"""阅卷器入口：先在后台启动成绩自动上传，再打开原来的阅卷器窗口。

上传逻辑在 report_upload.py（不属于阅卷代码，不参与阅卷指纹），出任何问题都不会影响阅卷器本身。
关闭自动上传：把同目录 upload-settings.json 里的 enabled 改成 false。
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def run():
    sys.path.insert(0, str(ROOT))
    try:
        import report_upload
        report_upload.start_background(ROOT)
    except Exception:          # 上传出任何问题都不能影响阅卷器本身
        pass
    from app import main
    main()


if __name__ == "__main__":
    run()
