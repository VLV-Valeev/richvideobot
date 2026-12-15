from array import array
import json
from pathlib import Path
import subprocess as sp
from tempfile import TemporaryDirectory
import unittest

from videobot1.render import render, render_format2


def ffmpeg(*args):
    return sp.check_output(['ffmpeg', '-nostdin', '-v', 'error', *map(str, args)])


def probe(path):
    return json.loads(sp.check_output(['ffprobe', '-v', 'error', '-show_streams', '-of', 'json', path]))['streams']


def color_at(path, at, x, y):
    pixel = ffmpeg('-ss', at, '-i', path, '-vf', f'crop=2:2:{x}:{y}', '-frames:v', 1,
                   '-pix_fmt', 'rgb24', '-threads', 1, '-f', 'rawvideo', '-')[:3]
    return tuple(value > 128 for value in pixel)


class Format2Rendering(unittest.TestCase):
    def test_short_source_without_layers_keeps_approved_placement(self):
        with TemporaryDirectory() as tmp:
            source, out = (Path(tmp) / s for s in ('source.mp4', 'out.mp4'))
            ffmpeg('-f', 'lavfi', '-i', 'color=red:s=180x320:r=30', '-t', '0.1', source)
            render_format2(source=source, output=out)
            video, = probe(out)
            self.assertEqual((video['width'], video['height'], video['codec_name'],
                              video['r_frame_rate'], video['sample_aspect_ratio'], video['nb_frames']),
                             (1080, 1920, 'h264', '30/1', '1:1', '3'))
            self.assertEqual(color_at(out, '0', 118, 524), (False, False, False))
            self.assertEqual(color_at(out, '0', 116, 526), (False, False, False))
            self.assertEqual(color_at(out, '0', 118, 526), (True, False, False))
            self.assertEqual(color_at(out, '0', 960, 526), (True, False, False))
            self.assertEqual(color_at(out, '0', 962, 526), (False, False, False))

    def test_subframe_source_still_renders_its_picture(self):
        with TemporaryDirectory() as tmp:
            source, out = (Path(tmp) / s for s in ('source.mp4', 'out.mp4'))
            ffmpeg('-f', 'lavfi', '-i', 'color=red:s=180x320:r=120', '-frames:v', 1, source)
            render_format2(source, out)
            self.assertEqual(probe(out)[0]['nb_frames'], '1')
            self.assertEqual(color_at(out, '0', 540, 920), (True, False, False))

    def test_layers_loop_in_approved_positions_through_last_source_frame(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = {}
            for name, color, size, seconds in (
                ('source', 'red', '180x320', '2.8'),
                ('background', 'white', '180x320', '0.2'),
                ('upper', 'blue', '180x102', '0.3'),
                ('banner', 'yellow', '160x44', '0.2'),
            ):
                paths[name] = root / f'{name}.mp4'
                filters = f'color={color}:s={size}:r=30'
                if name == 'banner':
                    filters += ",drawbox=color=magenta:t=fill:enable='gte(n,3)'"
                audio = ['-f', 'lavfi', '-i', 'sine=frequency=220'] if name == 'upper' else []
                ffmpeg('-f', 'lavfi', '-i', filters, *audio, '-t', seconds, paths[name])
            out = root / 'out.mp4'
            render_format2(output=out, **paths)
            video, = probe(out)  # Overlay audio is not part of the output.
            self.assertEqual(video['nb_frames'], '84')
            blue, yellow, magenta = (False, False, True), (True, True, False), (True, False, True)
            red, white = (True, False, False), (True, True, True)
            for at, x, y, expected in (
                ('1.966', 150, 454, blue), ('2', 146, 454, blue), ('2', 148, 452, blue),
                ('2', 148, 454, yellow), ('2.6', 930, 454, yellow),
                ('2.766', 930, 454, magenta), ('2.766', 932, 454, blue),
                ('2.766', 0, 574, blue), ('2.766', 0, 576, white), ('2.766', 148, 676, red),
            ):
                with self.subTest(at=at, x=x, y=y):
                    self.assertEqual(color_at(out, at, x, y), expected)

    def test_static_banner_is_skipped_when_source_ends_at_its_start(self):
        with TemporaryDirectory() as tmp:
            source, banner, out = (Path(tmp) / s for s in ('source.mp4', 'banner.png', 'out.mp4'))
            ffmpeg('-f', 'lavfi', '-i', 'color=red:s=180x320:r=30', '-t', '2', source)
            ffmpeg('-f', 'lavfi', '-i', 'color=yellow:s=160x44', '-frames:v', 1, '-threads', 1, banner)
            render_format2(source, out, banner=banner)
            self.assertEqual(probe(out)[0]['nb_frames'], '60')
            self.assertEqual(color_at(out, '1.966', 148, 454), (False, False, False))

    def test_hook_appends_at_next_frame_even_after_one_frame_source(self):
        with TemporaryDirectory() as tmp:
            source, hook, out = (Path(tmp) / s for s in ('source.mp4', 'hook.mp4', 'out.mp4'))
            ffmpeg('-f', 'lavfi', '-i', 'color=red:s=180x320:r=30', '-frames:v', 1, source)
            ffmpeg('-f', 'lavfi', '-i', 'color=lime:s=320x180:r=30', '-frames:v', 3, hook)
            render_format2(source, out, hook=hook)
            video, = probe(out)
            self.assertEqual(video['nb_frames'], '4')
            self.assertEqual(color_at(out, '0', 540, 920), (True, False, False))
            for at in ('0.033', '0.1'):
                for x, y in ((0, 0), (540, 920), (1078, 1918)):
                    self.assertEqual(color_at(out, at, x, y), (False, True, False))

    def test_audio_is_concatenated_with_silence_only_for_missing_segments(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            duration = '0.3'
            paths = {}
            for role, frequency in (('source', 440), ('hook', 880)):
                for sound in (False, True):
                    path = paths[role, sound] = root / f'{role}-{sound}.mp4'
                    audio = ['-f', 'lavfi', '-i', f'sine=frequency={frequency}'] if sound else []
                    ffmpeg('-f', 'lavfi', '-i', 'color=red:s=180x320:r=30', *audio, '-t', duration, path)
            for source_sound, hook_sound in ((True, True), (True, False), (False, True)):
                with self.subTest(source_sound=source_sound, hook_sound=hook_sound):
                    out = root / f'{source_sound}-{hook_sound}.mp4'
                    render_format2(paths['source', source_sound], out, hook=paths['hook', hook_sound])
                    video, audio = probe(out)
                    self.assertEqual(video['nb_frames'], '18')
                    self.assertAlmostEqual(float(audio['duration']), .6, delta=.002)
                    samples = array('h', ffmpeg('-i', out, '-vn', '-ac', 1, '-ar', 48000, '-f', 's16le', '-'))
                    for start, sound, frequency in ((0, source_sound, 440), (14400, hook_sound, 880)):
                        middle = samples[start + 2400:start + 7200]
                        if sound:
                            crossings = sum(a <= 0 < b for a, b in zip(middle, middle[1:]))
                            self.assertAlmostEqual(crossings, frequency / 10, delta=1)
                        else:
                            self.assertLess(max(map(abs, middle)), 20)
            out = root / 'source-only.mp4'
            render_format2(paths['source', True], out)
            self.assertEqual([stream['codec_type'] for stream in probe(out)], ['video', 'audio'])


class Format3Rendering(unittest.TestCase):
    def test_hook_splits_source_and_preserves_second_half_and_audio(self):
        with TemporaryDirectory() as tmp:
            source, hook, out = (Path(tmp) / s for s in ('source.mp4', 'hook.mp4', 'out.mp4'))
            ffmpeg('-f', 'lavfi', '-i', "color=red:s=180x320:r=30,drawbox=color=blue:t=fill:enable='gte(n,9)'",
                   '-f', 'lavfi', '-i', 'sine=frequency=440', '-t', '0.6', source)
            ffmpeg('-f', 'lavfi', '-i', 'color=lime:s=180x320:r=30',
                   '-f', 'lavfi', '-i', 'sine=frequency=880', '-t', '0.2', hook)
            render_format2(source, out, hook=hook, hook_in_middle=True)
            video, track = probe(out)
            self.assertEqual(video['nb_frames'], '24')
            self.assertAlmostEqual(float(track['duration']), .8, delta=.002)
            for at, color in [('0.266', (True, False, False)), ('0.3', (False, True, False)),
                              ('0.466', (False, True, False)), ('0.5', (False, False, True))]:
                self.assertEqual(color_at(out, at, 540, 920), color)
            pcm = array('h', ffmpeg('-i', out, '-vn', '-ac', 1, '-ar', 48000, '-f', 's16le', '-'))
            for start, frequency in [(0, 440), (14400, 880), (24000, 440)]:
                middle = pcm[start + 2400:start + 7200]
                crossings = sum(a <= 0 < b for a, b in zip(middle, middle[1:]))
                self.assertAlmostEqual(crossings, frequency / 10, delta=1)


class Rendering(unittest.TestCase):
    def test_source_controls_duration_and_audio(self):
        with TemporaryDirectory() as tmp:
            for sound in (False, True):
                source, result = (Path(tmp) / f'{n}-{sound}.mp4' for n in ('in', 'out'))
                audio = ['-f', 'lavfi', '-i', 'sine=frequency=440', '-c:a', 'aac'] if sound else []
                ffmpeg('-y', '-f', 'lavfi', '-i', 'color=red:s=360x640:r=30', *audio,
                       '-t', '0.5', '-c:v', 'libx264', source)
                render(source, result)
                streams = probe(result)
                v = streams[0]
                self.assertEqual((v['width'], v['height'], v['codec_name'], v['r_frame_rate']),
                                 (1080, 1920, 'h264', '30/1'))
                self.assertEqual((v['sample_aspect_ratio'], v['display_aspect_ratio']), ('1:1', '9:16'))
                self.assertAlmostEqual(float(v['duration']), .5, delta=1/30)
                self.assertEqual([x['codec_name'] for x in streams[1:]], ['aac'] if sound else [])

    def test_layers_and_gapless_banner_to_hook(self):
        def pixel(path, at, x, y):
            return ffmpeg('-ss', at, '-i', path, '-vf', f'crop=2:2:{x}:{y}', '-frames:v', 1,
                          '-pix_fmt', 'rgb24', '-threads', 1, '-f', 'rawvideo', '-')[:3]

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            layers = {}
            for name, color, size, duration in (
                ('source', 'red', '180x320', '3.2'), ('background', 'white', '180x320', '.5'),
                ('upper', 'blue', '320x180', '.5'), ('banner', 'yellow', '320x88', '.5'),
                ('hook', 'lime,drawbox=x=130:y=60:w=60:h=60:color=magenta:t=fill', '320x180', '0.5'),
            ):
                path = root / f'{name}.mp4'
                base, _, filt = color.partition(',')
                ffmpeg('-f', 'lavfi', '-i', f'color={base}:s={size}:r=30' + (',' + filt if filt else ''),
                       '-t', float(duration), '-c:v', 'libx264', path)
                layers[name] = path
            out = root / 'out.mp4'
            render(layers.pop('source'), out, **layers, chroma_key=True)
            def color_at(at, x, y):
                return tuple(v > 128 for v in pixel(out, at, x, y))
            self.assertEqual(color_at('2.5', 50, 900), (True, True, True))  # looping white background
            self.assertEqual(color_at('2.5', 500, 300), (False, False, True))  # looping blue upper
            self.assertEqual(color_at('1.966', 530, 610), (False, False, True))
            self.assertEqual(color_at('2.0', 530, 610), (True, True, False))
            self.assertEqual(color_at('2.666', 530, 610), (True, True, False))  # banner loop
            self.assertEqual(color_at('2.7', 530, 610), (True, False, True))  # first hook frame
            self.assertEqual(color_at('2.7', 300, 610), (False, False, True))
            self.assertEqual(color_at('3.166', 530, 610), (True, False, True))  # last frame
            self.assertAlmostEqual(float(probe(out)[0]['duration']), 3.2, delta=1/30)

    def test_static_banner_does_not_extend_short_source(self):
        with TemporaryDirectory() as tmp:
            source, banner, out = (Path(tmp) / s for s in ('in.mp4', 'banner.png', 'out.mp4'))
            ffmpeg('-f', 'lavfi', '-i', 'color=blue:s=360x640:r=30', '-t', '2.2', source)
            ffmpeg('-f', 'lavfi', '-i', 'color=yellow:s=320x88', '-frames:v', 1, '-threads', 1, banner)
            render(source, out, banner=banner)
            self.assertAlmostEqual(float(probe(out)[0]['duration']), 2.2, delta=1/30)
            pixel = ffmpeg('-ss', '2.166', '-i', out, '-vf', 'crop=2:2:530:610', '-frames:v', 1,
                           '-pix_fmt', 'rgb24', '-threads', 1, '-f', 'rawvideo', '-')[:3]
            self.assertEqual(tuple(v > 128 for v in pixel), (True, True, False))
