import subprocess
import re
import os
import sys
from collections import OrderedDict

# --- 配置区域 ---
# 强制 UTF-8 输出
sys.stdout.reconfigure(encoding="utf-8")

# 路径配置
ENCODER_DIR = r"C:\Program Files\foobar2000\encoders"
FLAC_EXE = os.path.join(ENCODER_DIR, "flac.exe")
METAFLAC_EXE = os.path.join(ENCODER_DIR, "metaflac.exe")
SOURCE_FILE = "audio.flac"


class Track:
    def __init__(self, number, title, index_time_str, sample_rate):
        self.number = int(number)
        self.title = title
        mm, ss, ff = map(int, index_time_str.split(":"))
        self.seconds = (mm * 60) + ss + (ff / 75.0)
        self.start_sample = int(self.seconds * sample_rate)


def get_stream_info():
    raw = subprocess.check_output(
        [METAFLAC_EXE, "--list", "--block-type=STREAMINFO", SOURCE_FILE]
    )
    content = raw.decode("utf-8", "ignore")
    rate = int(re.search(r"sample_rate: (\d+) Hz", content).group(1))
    total = int(re.search(r"total samples: (\d+)", content).group(1))
    return rate, total


def extract_cue_data(rate):
    print(">>> 解析 CUE 数据...", flush=True)
    raw_tags = subprocess.check_output(
        [METAFLAC_EXE, "--export-tags-to=-", SOURCE_FILE]
    )
    tag_content = raw_tags.decode("utf-8", "ignore")

    cuesheet_lines, in_cue = [], False
    for line in tag_content.splitlines():
        if line.upper().startswith("CUESHEET="):
            in_cue = True
            cuesheet_lines.append(line[9:])
        elif in_cue:
            if "=" in line and not any(
                line.strip().upper().startswith(k)
                for k in ["TRACK", "INDEX", "TITLE", "REM", "FILE"]
            ):
                in_cue = False
            else:
                cuesheet_lines.append(line)

    tracks, curr_num, curr_title = [], None, None
    for line in cuesheet_lines:
        line = line.strip()
        m_track = re.search(r"TRACK (\d+) AUDIO", line, re.I)
        if m_track:
            curr_num = int(m_track.group(1))
            continue
        if curr_num is not None:
            m_title = re.search(r'^TITLE "(.*)"', line, re.I)
            if m_title:
                curr_title = m_title.group(1)
                continue
            m_index = re.search(r"INDEX 01 (\d+):(\d{2}):(\d{2})", line, re.I)
            if m_index:
                tracks.append(
                    Track(
                        curr_num,
                        curr_title,
                        f"{m_index.group(1)}:{m_index.group(2)}:{m_index.group(3)}",
                        rate,
                    )
                )
                curr_num = None
    return tracks


def sanitize_filename(name):
    name = name.replace('"', "'")
    return re.sub(r"[\\/:*?<>|]", "", name).strip()


def format_time(seconds):
    m, s = divmod(int(seconds), 60)
    f = int((seconds - int(seconds)) * 75)
    return f"{m:02d}:{s:02d}:{f:02d}"


def main():
    if not os.path.exists(FLAC_EXE) or not os.path.exists(METAFLAC_EXE):
        print(f"错误: 找不到编码器: {ENCODER_DIR}")
        return

    rate, total_samples = get_stream_info()
    all_tracks = extract_cue_data(rate)
    if not all_tracks:
        return

    print(f">>> 采样率: {rate} Hz, 音轨数: {len(all_tracks)}")

    # 逻辑分组
    groups = OrderedDict()
    for t in all_tracks:
        key = t.title.split(":")[0].strip() if ":" in t.title else t.title
        if key not in groups:
            groups[key] = []
        groups[key].append(t)

    # 1. 导出封面
    has_cover = False
    subprocess.run(
        [METAFLAC_EXE, "--export-picture-to=cover_tmp.jpg", SOURCE_FILE],
        stderr=subprocess.DEVNULL,
    )
    if os.path.exists("cover_tmp.jpg"):
        has_cover = True

    # 2. 准备纯净全局标签
    raw_tags = subprocess.check_output(
        [METAFLAC_EXE, "--export-tags-to=-", SOURCE_FILE]
    )
    clean_tags = []
    ignore_keys = [
        "CUESHEET",
        "TRACKNUMBER",
        "TITLE",
        "TRACKTOTAL",
        "TOTALTRACKS",
        "DISCNUMBER",
        "ISRC",
    ]
    for line in raw_tags.decode("utf-8", "ignore").splitlines():
        if "=" in line:
            k = line.split("=")[0].upper()
            if k not in ignore_keys and not k.startswith("CUE_TRACK"):
                clean_tags.append(line)

    with open("tags_base.txt", "w", encoding="utf-8") as f:
        f.write("\n".join(clean_tags))

    # 3. 执行处理
    count = 1
    for group_name, g_tracks in groups.items():
        start_sample = g_tracks[0].start_sample
        last_idx = all_tracks.index(g_tracks[-1])
        end_sample = (
            all_tracks[last_idx + 1].start_sample
            if last_idx < len(all_tracks) - 1
            else total_samples
        )

        safe_name = sanitize_filename(group_name) + ".flac"
        print(f"[{count}/{len(groups)}] 处理: {safe_name}")

        # 切割 (Pipe)
        p1 = subprocess.Popen(
            [
                FLAC_EXE,
                "-dcs",
                f"--skip={start_sample}",
                f"--until={end_sample}",
                SOURCE_FILE,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        p2 = subprocess.Popen(
            [FLAC_EXE, "-", "-o", safe_name, "--silent"],
            stdin=p1.stdout,
            stderr=subprocess.DEVNULL,
        )
        p1.stdout.close()
        p2.communicate()

        if p2.returncode == 0:
            # 导入基础标签 & 封面
            subprocess.call(
                [METAFLAC_EXE, "--import-tags-from=tags_base.txt", safe_name],
                stderr=subprocess.DEVNULL,
            )
            if has_cover:
                subprocess.call(
                    [METAFLAC_EXE, "--import-picture-from=cover_tmp.jpg", safe_name],
                    stderr=subprocess.DEVNULL,
                )

            # 写入标题
            file_title = group_name if len(g_tracks) > 1 else g_tracks[0].title
            with open("tag_title.txt", "w", encoding="utf-8") as f:
                f.write(f"TITLE={file_title}")
            subprocess.call(
                [METAFLAC_EXE, "--import-tags-from=tag_title.txt", safe_name],
                stderr=subprocess.DEVNULL,
            )

            # 写入音轨号 & CUE
            start_num = g_tracks[0].number
            subprocess.call(
                [METAFLAC_EXE, f"--set-tag=TRACKNUMBER={start_num}", safe_name],
                stderr=subprocess.DEVNULL,
            )

            if len(g_tracks) > 1:
                cue_lines = [f'FILE "{safe_name}" WAVE']
                base_sec = g_tracks[0].seconds
                for gt in g_tracks:
                    time_str = format_time(gt.seconds - base_sec)
                    cue_lines.append(
                        f'  TRACK {gt.number:02d} AUDIO\n    TITLE "{gt.title}"\n    INDEX 01 {time_str}'
                    )

                with open("cue_blob.txt", "w", encoding="utf-8") as f:
                    f.write("\n".join(cue_lines))
                subprocess.call(
                    [
                        METAFLAC_EXE,
                        f"--set-tag-from-file=CUESHEET=cue_blob.txt",
                        safe_name,
                    ],
                    stderr=subprocess.DEVNULL,
                )

        count += 1

    # 清理
    for f in ["tags_base.txt", "tag_title.txt", "cue_blob.txt", "cover_tmp.jpg"]:
        if os.path.exists(f):
            os.remove(f)

    print("\n>>> 处理完成。", flush=True)


if __name__ == "__main__":
    main()
