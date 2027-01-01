import os, glob, time, json, shutil, smtplib, subprocess, re, hashlib
from urllib.parse import urlparse
from email.message import EmailMessage

import requests
import yt_dlp

GRAPH = 'https' + '://graph.facebook.com/v23.0'
GRAPH_VIDEO = 'https' + '://graph-video.facebook.com/v23.0'
POSTZEN_API_URL = 'https' + '://api.postzen.dev/v1'
POSTZEN_API_KEY = os.environ.get('POSTZEN_API_KEY', '').strip()
DEFAULT_POSTZEN_TIKTOK_ID = 'j971rv7fd0pt6g10v6wjrfcs718mcmn1'

APIFY_API_BASE = 'https' + '://api.apify.com/v2'
APIFY_TOKEN = os.environ.get('APIFY_TOKEN', '').strip()
APIFY_IG_POSTS_ACTOR = 'intropix~instagram-posts-reels-scraper'
APIFY_IG_STORIES_ACTOR = 'intropix~instagram-stories-scraper'
IG_POSTS_INTERVAL_SEC = 7200     # every 2 hours (12x/day)
IG_STORIES_INTERVAL_SEC = 10800  # every 3 hours (8x/day)

YT_BASE = 'https' + '://www.youtube.com'
IG_BASE = 'https' + '://www.instagram.com'
FB_BASE = 'https' + '://www.facebook.com'

TMP_DIR = '/tmp/fb_auto'
TMP_VID = os.path.join(TMP_DIR, 'vid')
TMP_IG = os.path.join(TMP_DIR, 'ig')
YT_COOKIES = os.path.join(TMP_DIR, 'yt_cookies.txt')
TT_COOKIES = os.path.join(TMP_DIR, 'tt_cookies.txt')
CONFIG_PATH = 'config.json'
SEEN_PATH = 'seen.json'
MAX_SEEN_PER_PAGE = 1000

IMG_EXTS = {'.jpg', '.jpeg', '.png', '.webp'}
VID_EXTS = {'.mp4', '.mov', '.mkv', '.webm', '.m4v'}

EMAIL_FROM = os.environ.get('EMAIL_FROM', '').strip()
EMAIL_APP_PASSWORD = os.environ.get('EMAIL_APP_PASSWORD', '').strip()
EMAIL_TO = os.environ.get('EMAIL_TO', '').strip()

os.makedirs(TMP_VID, exist_ok=True)
os.makedirs(TMP_IG, exist_ok=True)


def clean_dir(d):
    if os.path.exists(d):
        shutil.rmtree(d)
    os.makedirs(d, exist_ok=True)


def load_json(path, default):
    if os.path.exists(path):
        try:
            with open(path, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception as e:
            print(f'[WARN] Could not read {path}: {e}')
    return default


def save_json(path, data):
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def add_seen(page_seen_list, key):
    if not key:
        return page_seen_list
    if key not in page_seen_list:
        page_seen_list.append(key)
    if len(page_seen_list) > MAX_SEEN_PER_PAGE:
        page_seen_list = page_seen_list[-MAX_SEEN_PER_PAGE:]
    return page_seen_list


def safe_json(resp):
    try:
        return resp.json()
    except Exception:
        return {'error': {'message': f'HTTP {resp.status_code}: {(resp.text or "")[:300]}'}}


def normalize_ig_username(raw):
    raw = (raw or '').strip()
    if not raw:
        return ''
    if 'instagram.com' in raw:
        parts = [p for p in urlparse(raw).path.split('/') if p]
        if not parts:
            return ''
        if parts[0].lower() == 'stories' and len(parts) > 1:
            return parts[1].lstrip('@')
        return parts[0].lstrip('@')
    return raw.lstrip('@').strip('/')


def make_caption_title(caption, fallback):
    caption = (caption or '').strip()
    if not caption:
        return fallback, ''
    first_line = next((ln.strip() for ln in caption.splitlines() if ln.strip()), fallback)
    return first_line[:100], caption


def make_url_fp(url):
    try:
        path = urlparse(url or '').path.rstrip('/')
        if not path:
            return ''
        return hashlib.sha1(path.encode('utf-8')).hexdigest()[:16]
    except Exception:
        return ''


def limit_tiktok_hashtags(text, max_tags=5):
    count = 0

    def repl(match):
        nonlocal count
        count += 1
        return match.group(0) if count <= max_tags else ''

    cleaned = re.sub(r'#\S+', repl, text or '')
    cleaned = re.sub(r'[ \t]{2,}', ' ', cleaned)
    cleaned = re.sub(r'\n{3,}', '\n\n', cleaned)
    return cleaned.strip()


def send_email(enabled, subject, body):
    if not enabled or not (EMAIL_FROM and EMAIL_APP_PASSWORD and EMAIL_TO):
        return
    try:
        msg = EmailMessage()
        msg['Subject'] = subject
        msg['From'] = EMAIL_FROM
        msg['To'] = EMAIL_TO
        msg.set_content(body)
        with smtplib.SMTP_SSL('smtp.gmail.com', 465, timeout=60) as s:
            s.login(EMAIL_FROM, EMAIL_APP_PASSWORD)
            s.send_message(msg)
    except Exception as e:
        print(f'[WARN] Email failed: {e}')


def probe_streams(src):
    try:
        r = subprocess.run(
            ['ffprobe', '-v', 'error', '-show_entries', 'stream=codec_type,codec_name,pix_fmt', '-of', 'json', src],
            capture_output=True, text=True, check=True
        )
        streams = json.loads(r.stdout).get('streams', [])
        v = next((s for s in streams if s.get('codec_type') == 'video'), {})
        a = next((s for s in streams if s.get('codec_type') == 'audio'), {})
        return v.get('codec_name'), v.get('pix_fmt'), a.get('codec_name')
    except Exception:
        return None, None, None


def convert_video(src, out_path, extra_audio=None):
    vcodec, pix_fmt, acodec = probe_streams(src)
    ext = os.path.splitext(src)[1].lower()
    if extra_audio and os.path.exists(extra_audio):
        subprocess.run([
            'ffmpeg', '-y', '-i', src, '-i', extra_audio,
            '-map', '0:v:0', '-map', '1:a:0',
            '-c:v', 'libx264', '-profile:v', 'high', '-pix_fmt', 'yuv420p',
            '-crf', '18', '-preset', 'fast',
            '-c:a', 'aac', '-b:a', '192k', '-ar', '44100',
            '-shortest', '-movflags', '+faststart', out_path
        ], check=True, capture_output=True)
    else:
        copied = False
        if ext == '.mp4' and vcodec == 'h264' and pix_fmt == 'yuv420p' and acodec in (None, 'aac'):
            try:
                subprocess.run([
                    'ffmpeg', '-y', '-i', src,
                    '-map', '0:v:0', '-map', '0:a?',
                    '-c', 'copy', '-movflags', '+faststart', out_path
                ], check=True, capture_output=True)
                copied = True
            except Exception:
                copied = False
        if not copied:
            subprocess.run([
                'ffmpeg', '-y', '-i', src,
                '-map', '0:v:0', '-map', '0:a?',
                '-c:v', 'libx264', '-profile:v', 'high', '-pix_fmt', 'yuv420p',
                '-crf', '18', '-preset', 'fast',
                '-c:a', 'aac', '-b:a', '192k', '-ar', '44100',
                '-movflags', '+faststart', out_path
            ], check=True, capture_output=True)
    if os.path.exists(src):
        os.remove(src)


def photo_with_audio_to_video(photo_path, audio_path, out_path, duration=15):
    subprocess.run([
        'ffmpeg', '-y',
        '-loop', '1', '-i', photo_path,
        '-i', audio_path,
        '-map', '0:v:0', '-map', '1:a:0',
        '-c:v', 'libx264', '-tune', 'stillimage', '-pix_fmt', 'yuv420p',
        '-vf', 'scale=trunc(iw/2)*2:trunc(ih/2)*2',
        '-c:a', 'aac', '-b:a', '192k', '-ar', '44100',
        '-t', str(duration), '-shortest', '-movflags', '+faststart', out_path
    ], check=True, capture_output=True)


def ensure_jpg(src, out_path):
    ext = os.path.splitext(src)[1].lower()
    if ext in ('.jpg', '.jpeg', '.png'):
        shutil.copy2(src, out_path)
    else:
        subprocess.run(['ffmpeg', '-y', '-i', src, '-q:v', '2', out_path], check=True, capture_output=True)


def download_url_to_file(url, dest_path, timeout=180):
    headers = {
        'User-Agent': 'Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 Chrome/126.0 Mobile Safari/537.36'
    }
    with requests.get(url, headers=headers, stream=True, timeout=timeout) as r:
        r.raise_for_status()
        with open(dest_path, 'wb') as f:
            for chunk in r.iter_content(chunk_size=1024 * 256):
                if chunk:
                    f.write(chunk)
    return dest_path


def extract_audio_url(obj):
    if not isinstance(obj, dict):
        return ''
    for k in ('audio_url', 'music_url', 'sound_url', 'progressive_download_url'):
        v = obj.get(k)
        if isinstance(v, str) and v.startswith('http'):
            return v.strip()
    music = obj.get('music') or obj.get('music_info')
    if isinstance(music, dict):
        for k in ('audio_url', 'progressive_download_url', 'url'):
            v = music.get(k)
            if isinstance(v, str) and v.startswith('http'):
                return v.strip()
    return ''


def extract_music_label(obj):
    if not isinstance(obj, dict):
        return ''
    title = obj.get('music_title') or ''
    artist = obj.get('music_artist') or ''
    music = obj.get('music') or obj.get('music_info')
    if isinstance(music, dict):
        title = title or music.get('title') or music.get('song_name') or ''
        artist = artist or music.get('artist') or music.get('display_artist') or ''
    return f'{title} - {artist}'.strip(' -')


# ========== فحص المصادر ==========
def check_yt_channel(channel_url, include_shorts=False, shorts_only=True, limit=5):
    base = channel_url.strip().rstrip('/')
    if not base:
        return []
    if shorts_only:
        if base.endswith('/videos') or base.endswith('/streams'):
            base = base.rsplit('/', 1)[0]
        targets = [base if base.endswith('/shorts') else base + '/shorts']
    else:
        targets = [base if any(base.endswith(s) for s in ('/videos', '/shorts', '/streams')) else base + '/videos']
        if include_shorts and '/shorts' not in targets[0]:
            targets.append(base + '/shorts')

    found, seen_local = [], set()
    opts = {
        'extract_flat': True,
        'playlistend': limit,
        'quiet': True,
        'no_warnings': True,
        'ignoreerrors': True,
    }
    if os.path.exists(YT_COOKIES) and os.path.getsize(YT_COOKIES) > 0:
        opts['cookiefile'] = YT_COOKIES
    for turl in targets:
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(turl, download=False)
            for e in (info or {}).get('entries') or []:
                if not e or not e.get('id'):
                    continue
                vid = e['id']
                if vid in seen_local:
                    continue
                seen_local.add(vid)
                vurl = e.get('url') or f'{YT_BASE}/shorts/{vid}'
                if not vurl.startswith('http'):
                    vurl = f'{YT_BASE}/shorts/{vid}' if shorts_only else f'{YT_BASE}/watch?v={vid}'
                found.append({
                    'id': f'yt:{vid}',
                    'dedup_keys': [f'yt:{vid}'],
                    'url': vurl,
                    'kind': 'youtube',
                    'title': e.get('title') or vid,
                })
        except Exception as e:
            print(f'[WARN] YT check failed for {turl}: {e}')
    return found


def call_apify_actor(actor_id, payload, timeout=180):
    url = f'{APIFY_API_BASE}/acts/{actor_id}/run-sync-get-dataset-items'
    resp = requests.post(
        url,
        params={'token': APIFY_TOKEN},
        json=payload,
        timeout=timeout,
    )
    if resp.status_code not in (200, 201):
        raise RuntimeError(f'Apify HTTP {resp.status_code}: {(resp.text or "")[:250]}')
    data = resp.json()
    return data if isinstance(data, list) else []


def check_ig_apify(username, seen_store, want_posts=True, want_stories=False):
    user = normalize_ig_username(username)
    if not user:
        return [], False
    if not APIFY_TOKEN:
        print(f'[WARN] APIFY_TOKEN missing for {user}. Skipping Instagram check.')
        return [], False

    meta_root = seen_store.setdefault('_ig_meta', {})
    umeta = meta_root.setdefault(user, {})
    now = time.time()
    meta_changed = False
    found, seen_local = [], set()

    if want_posts:
        last_posts = float(umeta.get('last_posts_ts', 0) or 0)
        elapsed_p = now - last_posts
        if elapsed_p >= IG_POSTS_INTERVAL_SEC:
            umeta['last_posts_ts'] = int(now)
            meta_changed = True
            try:
                items = call_apify_actor(APIFY_IG_POSTS_ACTOR, {'usernames': [user], 'maxPosts': 1})
                print(f'[INFO] IG Apify posts/reels ({user}): {len(items)} item(s) returned.')
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    pk = str(item.get('post_pk') or item.get('id') or '').strip()
                    sc = str(item.get('shortcode') or '').strip()
                    uid = f'igp:{pk or sc}'
                    if not (pk or sc):
                        print(f'[WARN] IG Apify post missing id. keys={list(item.keys())[:10]}')
                        continue
                    if uid in seen_local:
                        continue
                    seen_local.add(uid)
                    ptype = str(item.get('post_type') or '').lower()
                    purl = item.get('permalink') or (f'{IG_BASE}/p/{sc}/' if sc else f'{IG_BASE}/{user}/')
                    kind = 'ig_reel' if ptype == 'reel' else 'ig_post'
                    caption = item.get('caption') or ''
                    media_list = item.get('media') or []
                    dedup_keys = [uid]
                    if sc:
                        dedup_keys.append(f'igsc:{sc}')
                    found.append({
                        'id': uid,
                        'dedup_keys': dedup_keys,
                        'url': purl,
                        'kind': kind,
                        'title': (caption.splitlines()[0] if caption else f'منشور {user}')[:60],
                        'apify_caption': caption,
                        'apify_media': media_list,
                        'apify_type': ptype,
                        'audio_url': extract_audio_url(item),
                        'music_label': extract_music_label(item),
                    })
            except Exception as e:
                print(f'[WARN] IG Apify posts check failed ({user}): {e}')
        else:
            rem_m = int((IG_POSTS_INTERVAL_SEC - elapsed_p) / 60)
            print(f'[INFO] IG posts ({user}): next check in ~{rem_m} min (saving Apify credit).')

    if want_stories:
        last_stories = float(umeta.get('last_stories_ts', 0) or 0)
        elapsed_s = now - last_stories
        if elapsed_s >= IG_STORIES_INTERVAL_SEC:
            umeta['last_stories_ts'] = int(now)
            meta_changed = True
            try:
                items = call_apify_actor(APIFY_IG_STORIES_ACTOR, {'usernames': [user], 'maxResults': 3})
                print(f'[INFO] IG Apify stories ({user}): {len(items)} item(s) returned.')
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    spk = str(item.get('story_pk') or item.get('id') or '').strip()
                    if not spk:
                        print(f'[WARN] IG Apify story missing id. keys={list(item.keys())[:10]}')
                        continue
                    uid = f'igs:{spk}'
                    if uid in seen_local:
                        continue
                    seen_local.add(uid)
                    murl = (item.get('media_url') or '').strip()
                    mtype = str(item.get('media_type') or '').lower()
                    caption = item.get('caption') or ''
                    audio_url = extract_audio_url(item)
                    music_label = extract_music_label(item)
                    media_fp = make_url_fp(murl)
                    dedup_keys = [uid]
                    if media_fp:
                        dedup_keys.append(f'igsfp:{media_fp}')
                    found.append({
                        'id': uid,
                        'dedup_keys': dedup_keys,
                        'url': f'{IG_BASE}/stories/{user}/{spk}/',
                        'kind': 'ig_story',
                        'title': f'ستوري {user}',
                        'apify_caption': caption,
                        'apify_media': [{'media_type': mtype, 'media_url': murl, 'audio_url': audio_url}] if murl else [],
                        'apify_type': mtype,
                        'audio_url': audio_url,
                        'music_label': music_label,
                    })
            except Exception as e:
                print(f'[WARN] IG Apify stories check failed ({user}): {e}')
        else:
            rem_m = int((IG_STORIES_INTERVAL_SEC - elapsed_s) / 60)
            print(f'[INFO] IG stories ({user}): next check in ~{rem_m} min (saving Apify credit).')

    return found, meta_changed


# ========== التنزيل ==========
def download_yt(url, shorts_only=True):
    clean_dir(TMP_VID)
    for clients in (None, ['mweb'], ['tv'], ['web_safari'], ['android_vr']):
        opts = {
            'outtmpl': os.path.join(TMP_VID, 'video.%(ext)s'),
            'format': 'bv*[vcodec^=avc1]+ba[acodec^=mp4a]/b[ext=mp4]/bv*+ba/b',
            'merge_output_format': 'mp4',
            'quiet': True,
            'no_warnings': True,
        }
        if clients:
            opts['extractor_args'] = {'youtube': {'player_client': clients}}
        if os.path.exists(YT_COOKIES) and os.path.getsize(YT_COOKIES) > 0:
            opts['cookiefile'] = YT_COOKIES
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)
                if info.get('is_live') or info.get('live_status') in ('is_live', 'is_upcoming'):
                    return False, 'live', None
                if shorts_only:
                    dur = info.get('duration') or 0
                    w = info.get('width') or 0
                    h = info.get('height') or 0
                    if dur > 180 or (w and h and w > h):
                        return False, f'not_a_short (dur={dur}s, {w}x{h})', None
                ydl.download([url])
            vids = glob.glob(os.path.join(TMP_VID, 'video.*'))
            if vids:
                out_mp4 = os.path.join(TMP_VID, 'final.mp4')
                convert_video(vids[0], out_mp4)
                return True, '', {
                    'media_type': 'video',
                    'paths': [out_mp4],
                    'title': info.get('title') or '',
                    'description': info.get('description') or '',
                    'prepend_title': True,
                }
        except Exception as e:
            print(f'     [WARN] YT attempt ({clients or "default"}) failed: {str(e)[:200]}')
            clean_dir(TMP_VID)
    return False, 'yt_download_failed', None


def download_ig_apify(item):
    clean_dir(TMP_VID)
    clean_dir(TMP_IG)
    kind = item['kind']
    caption = (item.get('apify_caption') or '').strip()
    media_list = item.get('apify_media') or []
    item_audio_url = (item.get('audio_url') or '').strip()
    music_label = (item.get('music_label') or '').strip()
    if not media_list:
        return False, 'apify_no_media_url', None

    photos, videos = [], []
    for k, m in enumerate(media_list, 1):
        if not isinstance(m, dict):
            continue
        murl = (m.get('media_url') or '').strip()
        if not murl:
            continue
        mtype = str(m.get('media_type') or '').lower()
        slide_audio_url = (m.get('audio_url') or item_audio_url or '').strip()
        is_video = ('video' in mtype) or ('reel' in mtype) or murl.lower().split('?')[0].endswith('.mp4')

        audio_path = None
        if slide_audio_url and kind == 'ig_story':
            try:
                audio_path = os.path.join(TMP_IG, f'audio_{k}.m4a')
                download_url_to_file(slide_audio_url, audio_path)
            except Exception as e:
                print(f'     [WARN] Story audio download failed (slide {k}): {str(e)[:150]}')
                audio_path = None

        try:
            if is_video:
                raw_v = os.path.join(TMP_IG, f'raw_{k}.mp4')
                out_v = os.path.join(TMP_VID, f'vid_{k}.mp4')
                download_url_to_file(murl, raw_v)
                convert_video(raw_v, out_v, extra_audio=audio_path)
                videos.append(out_v)
            else:
                raw_i = os.path.join(TMP_IG, f'raw_{k}.jpg')
                out_i = os.path.join(TMP_VID, f'img_{k}.jpg')
                download_url_to_file(murl, raw_i)
                ensure_jpg(raw_i, out_i)
                if kind == 'ig_story' and audio_path:
                    out_v = os.path.join(TMP_VID, f'story_music_{k}.mp4')
                    photo_with_audio_to_video(out_i, audio_path, out_v, duration=15)
                    videos.append(out_v)
                    print(f'     [INFO] Photo story merged with audio ({music_label or "music"}).')
                else:
                    if kind == 'ig_story' and music_label:
                        print(f'     [INFO] Story has music tag "{music_label}" (no raw audio URL provided by IG/Apify).')
                    photos.append(out_i)
        except Exception as e:
            print(f'     [WARN] IG CDN download failed (slide {k}): {str(e)[:180]}')

    if not photos and not videos:
        return False, 'ig_cdn_download_failed', None

    fallback = 'ستوري إنستغرام' if kind == 'ig_story' else ('ريلز إنستغرام' if kind == 'ig_reel' else 'منشور إنستغرام')
    title, desc = make_caption_title(caption, fallback)

    if kind == 'ig_story':
        return True, '', {
            'media_type': 'story',
            'story_items': [('photo', p) for p in photos] + [('video', v) for v in videos],
            'title': title,
            'description': desc,
            'prepend_title': False,
        }

    # ريلز إنستقرام ← دائماً فيديو فيسبوك عادي (يدعم أي مدة بدون حد 90 ثانية)
    if kind == 'ig_reel' or (videos and not photos):
        return True, '', {
            'media_type': 'video',
            'paths': videos,
            'title': title,
            'description': desc,
            'prepend_title': False,
        }

    # صور فقط OR كاروسيل مختلط (صور بمنشور واحد + كل فيديو بمنشور منفصل)
    return True, '', {
        'media_type': 'photos',
        'paths': photos,
        'extra_videos': videos,
        'title': title,
        'description': desc,
        'prepend_title': False,
    }


# ========== النشر على فيسبوك (Resumable Chunked للفيديو الكبير) ==========
def publish_video(page_id, token, path, title, description, prepend_title=True):
    if not os.path.exists(path):
        return False, None, f'file_not_found: {path}'
    file_size = os.path.getsize(path)
    size_mb = file_size / (1024 * 1024)
    print(f'     -> Uploading video to Facebook ({size_mb:.1f} MB, chunked)...')
    full_desc = ((title + '\n\n' + description).strip() if prepend_title else (description or title).strip())
    endpoint = f'{GRAPH_VIDEO}/{page_id}/videos'

    init = safe_json(requests.post(
        endpoint,
        data={'access_token': token, 'upload_phase': 'start', 'file_size': str(file_size)},
        timeout=120,
    ))
    session_id = init.get('upload_session_id')
    vid = init.get('video_id')
    start_offset = int(init.get('start_offset', 0) or 0)
    end_offset = int(init.get('end_offset', 0) or 0)
    if not session_id or not vid:
        return False, None, f'upload_start_failed: {init}'

    with open(path, 'rb') as f:
        while start_offset < file_size:
            chunk_len = max(end_offset - start_offset, 0)
            if chunk_len <= 0:
                chunk_len = min(8 * 1024 * 1024, file_size - start_offset)
            f.seek(start_offset)
            chunk = f.read(chunk_len)
            if not chunk:
                break
            tr = safe_json(requests.post(
                endpoint,
                data={
                    'access_token': token,
                    'upload_phase': 'transfer',
                    'upload_session_id': session_id,
                    'start_offset': str(start_offset),
                },
                files={'video_file_chunk': ('chunk.mp4', chunk, 'application/octet-stream')},
                timeout=300,
            ))
            if 'start_offset' not in tr or 'end_offset' not in tr:
                return False, None, f'upload_transfer_failed: {tr}'
            new_start = int(tr['start_offset'])
            new_end = int(tr['end_offset'])
            if new_start == start_offset and new_end == end_offset:
                break
            start_offset, end_offset = new_start, new_end

    fin = safe_json(requests.post(
        endpoint,
        data={
            'access_token': token,
            'upload_phase': 'finish',
            'upload_session_id': session_id,
            'title': title[:255],
            'description': full_desc,
            'published': 'true',
        },
        timeout=300,
    ))
    if not (fin.get('success') or 'id' in fin):
        return False, None, f'upload_finish_failed: {fin}'

    link = f'{FB_BASE}/{vid}'
    for _ in range(30):
        r = safe_json(requests.get(f'{GRAPH}/{vid}', params={'fields': 'status', 'access_token': token}, timeout=60))
        phase = r.get('status', {}).get('video_status')
        if phase == 'ready':
            return True, link, ''
        if phase == 'error':
            return False, link, json.dumps(r, ensure_ascii=False)
        time.sleep(10)
    return True, link, ''


def publish_photos(page_id, token, photo_paths, caption):
    if len(photo_paths) == 1:
        with open(photo_paths[0], 'rb') as f:
            res = safe_json(requests.post(
                f'{GRAPH}/{page_id}/photos',
                data={'access_token': token, 'caption': caption, 'published': 'true'},
                files={'source': f},
                timeout=300,
            ))
        if 'id' not in res:
            return False, None, str(res)
        return True, f"{FB_BASE}/{res.get('post_id') or res['id']}", ''

    media_ids = []
    for p in photo_paths:
        with open(p, 'rb') as f:
            res = safe_json(requests.post(
                f'{GRAPH}/{page_id}/photos',
                data={'access_token': token, 'published': 'false'},
                files={'source': f},
                timeout=300,
            ))
        if 'id' not in res:
            return False, None, str(res)
        media_ids.append(res['id'])

    data = {'access_token': token, 'message': caption, 'published': 'true'}
    for idx, mid in enumerate(media_ids):
        data[f'attached_media[{idx}]'] = json.dumps({'media_fbid': mid})
    res = safe_json(requests.post(f'{GRAPH}/{page_id}/feed', data=data, timeout=300))
    if 'id' not in res:
        return False, None, str(res)
    return True, f"{FB_BASE}/{res['id']}", ''


def publish_photo_story(page_id, token, photo_path):
    with open(photo_path, 'rb') as f:
        up = safe_json(requests.post(
            f'{GRAPH}/{page_id}/photos',
            data={'access_token': token, 'published': 'false'},
            files={'source': f},
            timeout=300,
        ))
    if 'id' not in up:
        return False, None, str(up)
    res = safe_json(requests.post(
        f'{GRAPH}/{page_id}/photo_stories',
        data={'access_token': token, 'photo_id': up['id']},
        timeout=300,
    ))
    if not (res.get('success') or 'post_id' in res or 'id' in res):
        return False, None, str(res)
    return True, f'{FB_BASE}/{page_id}', ''


def publish_video_story(page_id, token, video_path):
    init = safe_json(requests.post(
        f'{GRAPH}/{page_id}/video_stories',
        data={'access_token': token, 'upload_phase': 'start'},
        timeout=120,
    ))
    if 'video_id' not in init or 'upload_url' not in init:
        return False, None, str(init)
    video_id, upload_url = init['video_id'], init['upload_url']
    file_size = os.path.getsize(video_path)
    with open(video_path, 'rb') as f:
        up = safe_json(requests.post(
            upload_url,
            headers={'Authorization': f'OAuth {token}', 'offset': '0', 'file_size': str(file_size)},
            data=f,
            timeout=900,
        ))
    if not up.get('success'):
        return False, None, str(up)
    fin = safe_json(requests.post(
        f'{GRAPH}/{page_id}/video_stories',
        data={'access_token': token, 'upload_phase': 'finish', 'video_id': video_id},
        timeout=300,
    ))
    if not (fin.get('success') or 'post_id' in fin or 'id' in fin):
        return False, None, str(fin)
    return True, f'{FB_BASE}/{page_id}', ''


# ========== النشر على تيك توك (PostZen أولاً، ثم الكوكيز كبديل) ==========
def publish_tiktok_postzen(video_path, title, description, account_id, item_id=''):
    if not POSTZEN_API_KEY:
        return False, 'missing_postzen_api_key'
    caption = (title or '').strip()
    extra = (description or '').strip()
    if extra and extra != caption:
        caption = (caption + '\n' + extra).strip()
    caption = limit_tiktok_hashtags(caption, max_tags=5)[:2000]

    req_id = hashlib.sha256(f'tiktok:{account_id}:{item_id or title}'.encode('utf-8')).hexdigest()[:32]
    headers = {
        'Authorization': f'Bearer {POSTZEN_API_KEY}',
        'Content-Type': 'application/json',
        'x-request-id': req_id,
    }
    try:
        fname = os.path.basename(video_path)
        presign = safe_json(requests.post(
            f'{POSTZEN_API_URL}/media/presign',
            headers=headers,
            json={'filename': fname, 'contentType': 'video/mp4'},
            timeout=60,
        ))
        upload_url = presign.get('uploadUrl')
        public_url = presign.get('publicUrl')
        if not upload_url or not public_url:
            return False, f'presign_failed: {str(presign)[:180]}'

        with open(video_path, 'rb') as f:
            put_res = requests.put(
                upload_url,
                headers={'Content-Type': 'video/mp4'},
                data=f,
                timeout=600,
            )
        if put_res.status_code not in (200, 201, 204):
            return False, f'upload_failed: HTTP {put_res.status_code}'

        payload = {
            'content': caption,
            'mediaItems': [{'url': public_url}],
            'publishNow': True,
            'platforms': [{
                'platform': 'tiktok',
                'accountId': account_id,
                'settings': {'privacyLevel': 'publicToEveryone'},
            }],
        }
        post_res = safe_json(requests.post(
            f'{POSTZEN_API_URL}/posts',
            headers=headers,
            json=payload,
            timeout=120,
        ))
        post_obj = post_res.get('post') or post_res.get('existingPost')
        if not post_obj:
            return False, f'post_failed: {str(post_res)[:200]}'
        return True, ''
    except Exception as e:
        return False, str(e)[:200]


def publish_tiktok_cookies(video_path, title, description):
    if not (os.path.exists(TT_COOKIES) and os.path.getsize(TT_COOKIES) > 0):
        return False, 'missing_tt_cookies'
    caption = (title or '').strip()
    extra = (description or '').strip()
    if extra and extra != caption:
        caption = (caption + '\n' + extra).strip()
    caption = limit_tiktok_hashtags(caption, max_tags=5)[:2000]
    try:
        from tiktok_uploader.upload import TikTokUploader
        uploader = TikTokUploader(cookies=TT_COOKIES, headless=True)
        failed = uploader.upload_video(video_path, description=caption)
        if failed:
            return False, f'tiktok_failed: {failed}'
        return True, ''
    except Exception as e:
        return False, str(e)[:200]


def publish_tiktok(video_path, title, description, pcfg, item_id=''):
    if POSTZEN_API_KEY:
        account_id = str(pcfg.get('postzen_tiktok_id') or DEFAULT_POSTZEN_TIKTOK_ID).strip()
        return publish_tiktok_postzen(video_path, title, description, account_id, item_id=item_id)
    return publish_tiktok_cookies(video_path, title, description)


def main():
    cfg = load_json(CONFIG_PATH, {})
    seen = load_json(SEEN_PATH, {})
    skip_old = bool(cfg.get('skip_old_first', True))
    email_on = bool(cfg.get('email', True))
    max_check = int(cfg.get('max_check_per_source', 5))
    seen_dirty = False

    for page_name, pcfg in cfg.get('pages', {}).items():
        if not pcfg.get('enabled'):
            print(f'[SKIP] {page_name} is disabled.')
            continue
        token = os.environ.get(pcfg.get('token_env', ''), '').strip()
        page_id = str(pcfg.get('id', '')).strip()
        if not token or not page_id:
            print(f'[WARN] Missing token or id for {page_name}.')
            continue

        yt_url = (pcfg.get('yt_channel') or '').strip()
        ig_user = normalize_ig_username(pcfg.get('ig_user') or '')
        if not yt_url and not ig_user:
            print(f'[SKIP] {page_name} has no YouTube/Instagram source.')
            continue

        raw_seen = seen.get(page_name, [])
        page_seen = list(raw_seen) if isinstance(raw_seen, list) else []
        page_seen_set = set(page_seen)
        is_first = page_name not in seen

        candidates = []
        shorts_only = bool(pcfg.get('yt_shorts_only', True))
        if yt_url:
            candidates.extend(check_yt_channel(
                yt_url,
                include_shorts=bool(pcfg.get('yt_shorts', True)),
                shorts_only=shorts_only,
                limit=max_check,
            ))
        if ig_user:
            ig_items, meta_changed = check_ig_apify(
                ig_user,
                seen,
                want_posts=bool(pcfg.get('ig_posts', True)),
                want_stories=bool(pcfg.get('ig_stories', False)),
            )
            if meta_changed:
                seen_dirty = True
            candidates.extend(ig_items)

        if is_first and skip_old:
            for c in candidates:
                for dk in c.get('dedup_keys') or [c['id']]:
                    page_seen = add_seen(page_seen, dk)
                    page_seen_set.add(dk)
            seen[page_name] = page_seen
            seen_dirty = True
            save_json(SEEN_PATH, seen)
            print(f'[INIT] Recorded {len(candidates)} existing items for {page_name}. Will publish only new ones.')
            continue

        new_items = []
        for c in candidates:
            keys = c.get('dedup_keys') or [c['id']]
            if any(k in page_seen_set for k in keys):
                continue
            new_items.append(c)
        print(f'[INFO] {page_name}: {len(new_items)} new item(s) found.')

        for item in reversed(new_items):
            print(f"  -> Processing {item['kind']}: {item['url']}")
            if item['kind'] == 'youtube':
                ok_dl, err_dl, data = download_yt(item['url'], shorts_only=shorts_only)
            else:
                ok_dl, err_dl, data = download_ig_apify(item)
            if not ok_dl:
                print(f'     [ERR] Download failed: {err_dl}')
                continue

            mtype = data['media_type']
            ok_pub, link, err_pub = False, None, ''
            published_links = []
            try:
                if mtype == 'video':
                    # يشمل يوتيوب شورتس + ريلز إنستقرام ← فيديو فيسبوك عادي بدون حد 90 ثانية
                    for v_idx, vpath in enumerate(data.get('paths') or [], 1):
                        sub_key = f"{item['id']}:v{v_idx}"
                        if sub_key in page_seen_set:
                            ok_pub = True
                            continue
                        ok1, link1, err1 = publish_video(page_id, token, vpath, data['title'],
                                                         data['description'], data.get('prepend_title', True))
                        if ok1:
                            ok_pub = True
                            link = link1
                            published_links.append(link1)
                            page_seen = add_seen(page_seen, sub_key)
                            page_seen_set.add(sub_key)
                            seen[page_name] = page_seen
                            save_json(SEEN_PATH, seen)
                        else:
                            err_pub = err1

                elif mtype == 'photos':
                    # 1) نشر جميع الصور معاً بمنشور واحد
                    photo_paths = data.get('paths') or []
                    if photo_paths:
                        sub_p_key = f"{item['id']}:photos"
                        if sub_p_key not in page_seen_set:
                            ok1, link1, err1 = publish_photos(page_id, token, photo_paths, data['description'])
                            if ok1:
                                ok_pub = True
                                link = link1
                                published_links.append(link1)
                                page_seen = add_seen(page_seen, sub_p_key)
                                page_seen_set.add(sub_p_key)
                                seen[page_name] = page_seen
                                save_json(SEEN_PATH, seen)
                            else:
                                err_pub = err1
                        else:
                            ok_pub = True

                    # 2) إذا وُجد فيديو مع الصور، نشر كل فيديو بمنشور منفصل مستقل
                    for v_idx, vpath in enumerate(data.get('extra_videos') or [], 1):
                        sub_v_key = f"{item['id']}:xv{v_idx}"
                        if sub_v_key in page_seen_set:
                            continue
                        print(f'     -> Mixed carousel: publishing video {v_idx} in a separate post...')
                        ok2, link2, err2 = publish_video(page_id, token, vpath, data['title'],
                                                         data['description'], prepend_title=False)
                        if ok2:
                            ok_pub = True
                            link = link2
                            published_links.append(link2)
                            page_seen = add_seen(page_seen, sub_v_key)
                            page_seen_set.add(sub_v_key)
                            seen[page_name] = page_seen
                            save_json(SEEN_PATH, seen)
                        else:
                            err_pub = err2

                elif mtype == 'story':
                    # ستوري إنستقرام فقط ← ستوري فيسبوك (فيديو بالصوت الأصلي أو صورة)
                    s_ok = 0
                    for s_idx, (skind, spath) in enumerate(data.get('story_items') or [], 1):
                        sub_s_key = f"{item['id']}:s{s_idx}"
                        if sub_s_key in page_seen_set:
                            s_ok += 1
                            continue
                        ok1, link1, err1 = publish_photo_story(page_id, token, spath) if skind == 'photo' else publish_video_story(page_id, token, spath)
                        if ok1:
                            s_ok += 1
                            link = link1
                            published_links.append(link1)
                            page_seen = add_seen(page_seen, sub_s_key)
                            page_seen_set.add(sub_s_key)
                            seen[page_name] = page_seen
                            save_json(SEEN_PATH, seen)
                        else:
                            err_pub = err1
                    ok_pub = s_ok > 0
            except Exception as e:
                err_pub = str(e)

            tt_note = ''
            if ok_pub and pcfg.get('tiktok_enabled') and mtype == 'video' and data.get('paths'):
                tt_user = pcfg.get('tiktok_user') or ''
                via = 'PostZen' if POSTZEN_API_KEY else 'Cookies'
                print(f'     -> Uploading to TikTok {tt_user} via {via}...')
                ok_tt, err_tt = publish_tiktok(data['paths'][0], data['title'], data['description'], pcfg, item_id=item['id'])
                if ok_tt:
                    print(f'     [OK] TikTok published ({tt_user}) via {via}')
                    tt_note = f'\n\nتيك توك ({tt_user}): تم النشر ✅ ({via})'
                else:
                    print(f'     [WARN] TikTok failed ({tt_user}): {err_tt}')
                    tt_note = f'\n\nتيك توك ({tt_user}): فشل النشر ⚠️ ({err_tt})'

            if ok_pub:
                for dk in item.get('dedup_keys') or [item['id']]:
                    page_seen = add_seen(page_seen, dk)
                    page_seen_set.add(dk)
                seen[page_name] = page_seen
                seen_dirty = True
                save_json(SEEN_PATH, seen)
                all_links = '\n'.join(published_links) if published_links else (link or '')
                print(f'     [OK] Published: {all_links}')
                send_email(
                    email_on,
                    f"تم النشر تلقائياً ({page_name}): {data['title']}",
                    f"الصفحة:\n{page_name}\n\nالعنوان:\n{data['title']}\n\nالوصف:\n{data['description']}\n\nرابط فيسبوك:\n{all_links}{tt_note}\n\nالرابط الأصلي:\n{item['url']}"
                )
            else:
                print(f'     [ERR] Publish failed: {err_pub[:300]}')

        if page_name not in seen:
            seen[page_name] = page_seen
            seen_dirty = True

    if seen_dirty:
        save_json(SEEN_PATH, seen)


if __name__ == '__main__':
    main()
