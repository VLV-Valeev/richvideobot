"""Local FFmpeg renderers for videobot1 layouts."""

from fractions import Fraction
import json
from pathlib import Path
import subprocess as sp

WIDTH, HEIGHT, SPLIT, FPS = 1080, 1920, 638, 30


def inspect(path: Path) -> dict:
    data = json.loads(sp.check_output([
        'ffprobe', '-v', 'error', '-show_streams', '-show_format', '-of', 'json', str(path),
    ]))
    video = next((s for s in data['streams'] if s['codec_type'] == 'video'
                  and not s.get('disposition', {}).get('attached_pic')), None)
    if video is None:
        raise ValueError(f'Нет видеодорожки: {path.name}')
    return {
        'index': video['index'],
        'duration': video.get('duration') or data['format'].get('duration'),
        'audio_index': next((s['index'] for s in data['streams'] if s['codec_type'] == 'audio'), None),
    }


def fit(w: int, h: int, mode: str) -> str:
    return (f'scale={w}:{h}:force_original_aspect_ratio={mode}'
            ':force_divisible_by=2:reset_sar=1')


def render(source: Path, output: Path, *, background: Path | None = None,
           upper: Path | None = None, banner: Path | None = None, hook: Path | None = None,
           chroma_key: bool = False, banner_delay: float = 2.0) -> None:
    if not 1 <= banner_delay <= 2:
        raise ValueError('Задержка баннера должна быть от 1 до 2 секунд')
    info = inspect(source)
    frames = round(Fraction(info['duration']) * FPS) if info['duration'] else 0
    if frames < 1:
        raise ValueError('Не удалось определить длительность исходника')
    duration = f'{frames / FPS:.9f}'
    delay = round(banner_delay * FPS)
    args = ['ffmpeg', '-nostdin', '-v', 'error', '-n', '-threads', '2', '-i', str(source)]
    graph = [f'color=black:s={WIDTH}x{HEIGHT}:r={FPS}:d={duration}[base]']
    current = 'base'
    inputs = 1

    def layer(path: Path, name: str, filters: str, *, y: str | int,
              repeat: bool = False, start: int = 0, end: int | None = None) -> None:
        nonlocal inputs, current
        still = path.suffix.lower() in {'.jpg', '.jpeg', '.png'}
        media = inspect(path)
        idx = inputs
        inputs += 1
        if still:
            args.extend(['-loop', '1', '-framerate', str(FPS)])
        elif repeat:
            args.extend(['-stream_loop', '-1'])
        args.extend(['-threads', '2', '-i', str(path)])
        graph.append(f"[{idx}:{media['index']}]setpts=PTS-STARTPTS,fps={FPS},{filters},"
                     f'setpts=PTS+{start}[{name}]')
        enabled = f"enable='gte(n,{start})" + (f'*lt(n,{end})' if end is not None else '') + "'"
        graph.append(f'[{current}][{name}]overlay=(W-w)/2:{y}:eof_action=pass:repeatlast=0:'
                     f'{enabled}[out_{name}]')
        current = f'out_{name}'

    def fill(w: int, h: int) -> str:
        return f"{fit(w, h, 'increase')},crop={w}:{h}"

    if background:
        layer(background, 'bg', fill(WIDTH, HEIGHT), y=0, repeat=True)
    if upper:
        layer(upper, 'top', fill(WIDTH, SPLIT), y=0, repeat=True)
    h = HEIGHT - SPLIT
    graph.append(f"[0:{info['index']}]setpts=PTS-STARTPTS,fps={FPS},{fill(824, h)}[src]")
    graph.append(f'[{current}][src]overlay=(W-w)/2:{SPLIT}:eof_action=pass[out_src]')
    current = 'out_src'

    hook_start = frames
    if hook:
        seconds = inspect(hook)['duration']
        if not seconds:
            raise ValueError('Не удалось определить длительность хука')
        hook_start = max(0, frames - max(1, round(Fraction(seconds) * FPS)))
        if banner:
            hook_start = max(delay, hook_start)
    if banner and delay < hook_start:
        layer(banner, 'banner', fit(824, 310, 'decrease'), y=f'{SPLIT}-24-h/2',
              repeat=True, start=delay, end=hook_start)
    if hook and hook_start < frames:
        filters = fit(1000, 564, 'decrease')
        if chroma_key:
            filters += ',chromakey=0x00ff00:0.23:0.06'
        layer(hook, 'hook', filters, y=f'{SPLIT}-h/2', start=hook_start)

    graph.append(f'[{current}]setsar=1[v]')
    sp.run([*args, '-filter_complex_threads', '2', '-filter_complex', ';'.join(graph),
            '-map', '[v]', '-map', '0:a:0?', '-t', duration, '-c:v', 'libx264',
            '-preset', 'veryfast', '-threads:v', '2', '-pix_fmt', 'yuv420p',
            '-c:a', 'aac', '-movflags', '+faststart', str(output)], check=True)


def render_format2(source: Path, output: Path, *, background: Path | None = None,
                   upper: Path | None = None, banner: Path | None = None,
                   hook: Path | None = None, hook_in_middle: bool = False) -> None:
    """Render the shared layout for formats 2 and 3.

    Only the source and hook contribute audio; a missing track is silent if the
    other segment has audio. Overlays never extend the source segment.
    """
    def frame_count(media: dict, role: str) -> int:
        try:
            duration = Fraction(media['duration'] or 0)
        except ValueError:
            duration = 0
        if duration <= 0:
            raise ValueError(f'Не удалось определить длительность {role}')
        return max(1, round(duration * FPS))

    info = inspect(source)
    body = frame_count(info, 'исходника')
    timing = f'setpts=PTS-STARTPTS,fps={FPS}:eof_action=pass,setsar=1'
    args = ['ffmpeg', '-nostdin', '-v', 'error', '-n', '-threads', '2', '-i', str(source)]
    graph = []
    inputs = 1

    def layer(path: Path, name: str, filters: str, frames: int, *, start: int = 0) -> None:
        nonlocal inputs
        media = inspect(path)
        if path.suffix.lower() in {'.jpg', '.jpeg', '.png'}:
            args.extend(['-loop', '1', '-framerate', str(FPS)])
        else:
            args.extend(['-stream_loop', '-1'])
        args.extend(['-threads', '2', '-i', str(path)])
        graph.append(f"[{inputs}:{media['index']}]{timing},trim=end_frame={frames},"
                     f'{filters},setpts=PTS+{start}[{name}]')
        inputs += 1

    canvas = f"{fit(WIDTH, HEIGHT, 'increase')},crop={WIDTH}:{HEIGHT}"
    if background is not None:
        layer(background, 'bg', canvas, body)
    else:
        graph.append(f'color=black:s={WIDTH}x{HEIGHT}:r={FPS},trim=end_frame={body}[bg]')

    # The upper panel covers the first 50 pixels of the source when present.
    graph.extend([
        f"[0:{info['index']}]{timing},scale=844:-2:reset_sar=1[src]",
        '[bg][src]overlay=(W-w)/2:526:eof_action=pass[lower]',
    ])
    current = 'lower'
    if upper is not None:
        layer(upper, 'top', f"{fit(WIDTH, 604, 'increase')},crop={WIDTH}:576:0:28", body)
        graph.append('[lower][top]overlay=0:0:shortest=1[panels]')
        current = 'panels'
    delay = 2 * FPS
    if banner is not None and body > delay:
        layer(banner, 'banner', 'scale=784:-2:reset_sar=1', body - delay, start=delay)
        graph.append(f"[{current}][banner]overlay=(W-w)/2:454:enable='gte(n,{delay})':"
                     'eof_action=pass:repeatlast=0[with_banner]')
        current = 'with_banner'
    graph.append(f'[{current}]trim=end_frame={body}[main]')
    video = '[main]'
    segments = [(0, info['audio_index'], 0, body)]
    if hook is not None:
        media = inspect(hook)
        tail = frame_count(media, 'хука')
        args.extend(['-threads', '2', '-i', str(hook)])
        graph.append(f"[{inputs}:{media['index']}]{timing},{canvas},"
                     f'tpad=stop_mode=clone:stop=1,trim=end_frame={tail}[hook]')
        hook_segment = (inputs, media['audio_index'], 0, tail)
        if hook_in_middle and body > 1:
            mid = (body + 1) // 2
            graph.extend(['[main]split=2[left][right]',
                          f'[left]trim=end_frame={mid},setpts=PTS-STARTPTS[first]',
                          f'[right]trim=start_frame={mid},setpts=PTS-STARTPTS[last]'])
            sequence = '[first][hook][last]'
            segments = [(0, info['audio_index'], 0, mid), hook_segment,
                        (0, info['audio_index'], mid, body)]
        else:
            sequence = '[main][hook]'
            segments.append(hook_segment)
        # Rebuild the CFR timestamps, including for a one-frame first segment.
        graph.append(f'{sequence}concat=n={len(segments)}:v=1:a=0,setpts=N/({FPS}*TB)[v]')
        video = '[v]'

    audio = []
    if any(stream is not None for _, stream, _, _ in segments):
        rate = 48000
        labels = []
        for n, (idx, stream, start, end) in enumerate(segments):
            first, last = start * rate // FPS, end * rate // FPS
            label = f'[a{n}]'
            if stream is None:
                filters = f'anullsrc=r={rate}:cl=stereo'
            else:
                filters = (f'[{idx}:{stream}]asetpts=PTS-STARTPTS,aresample={rate},'
                           f'aformat=channel_layouts=stereo,apad=whole_len={last}')
            graph.append(f'{filters},atrim=start_sample={first}:end_sample={last},asetpts=PTS-STARTPTS{label}')
            labels.append(label)
        track = labels[0]
        if len(labels) > 1:
            track = '[a]'
            graph.append(''.join(labels) + f'concat=n={len(labels)}:v=0:a=1' + track)
        audio = ['-map', track, '-c:a', 'aac', '-b:a', '160k']
    sp.run([*args, '-filter_complex_threads', '2', '-filter_complex', ';'.join(graph),
            '-map', video, *audio, '-r', str(FPS), '-fps_mode', 'cfr', '-c:v', 'libx264',
            '-preset', 'ultrafast', '-threads:v', '2', '-crf', '22', '-maxrate', '5M',
            '-bufsize', '5M', '-pix_fmt', 'yuv420p', '-movflags', '+faststart', str(output)],
           check=True)
