import os, glob, time, json, shutil, smtplib, subprocess, re, hashlib
from urllib.parse import urlparse
from email.message import EmailMessage

import requests
import yt_dlp

GRAPH = '[https://graph.facebook.com/v23.0](https://graph.facebook.com/v23.0)'
GRAPH_VIDEO = '[https://graph-video.facebook.com/v23.0](https://graph-video.facebook.com/v23.0)'
POSTZEN_API_URL = '[https://api.postzen.dev/v1](https://api.postzen.dev/v1)'
POSTZEN_API_KEY = os.environ.get('POSTZEN_API_KEY', '').strip()
DEFAULT_POSTZEN_TIKTOK_ID = 'j971rv7fd0pt6g10v6wjrfcs718mcmn1'

TMP_DIR = '/tmp/fb_auto'
TMP_VID = os.path.join(TMP_DIR, 'vid')
TMP_IG = os.path.join(TMP_DIR, 'ig')
YT_COOKIES = os.path.join(TMP_DIR, 'yt_cookies.txt')
IG_COOKIES = os.path.join(TMP_DIR, 'ig_cookies.txt')
TT_COOKIES = os.path.join(TMP_DIR, 'tt_cookies.txt')
CONFIG_PATH = 'config.json'
SEEN_PATH = 'seen.json'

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


def safe_json(resp):
    try:
        return resp.json()
    except Exception:
        return {'error': {'message': f'HTTP {resp.status_code}: {(resp.text or "")[:300]}'}}


def get_ig_cookie():
    if os.path.exists(IG_COOKIES) and os.path.getsize(IG_COOKIES) > 0:
        return IG_COOKIES
    if os.path.exists(YT_COOKIES) and os.path.getsize(YT_COOKIES) > 0:
        return YT_COOKIES
    return None


def classify_url(url):
    p = urlparse(url)
    host = p.netloc.lower()
    path = p.path.lower()
    if 'instagram.com' in host or 'instagr.am' in host:
        if '/stories/' in path:
            return 'ig_story'
        if '/reel/' in path or '/reels/' in path:
            return 'ig_reel'
        return 'ig_post'
    return 'youtube'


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


def convert_video(src, out_path):
    vcodec, pix_fmt, acodec = probe_streams(src)
    ext = os.path.splitext(src)[1].lower()
    copied = False
    if ext == '.mp4' and vcodec == 'h264' and pix_fmt == 'yuv420p' and acodec in (None, 'aac'):
        try:
            subprocess.run(['ffmpeg', '-y', '-i', src, '-c', 'copy', '-movflags', '+faststart', out_path],
                           check=True, capture_output=True)
            copied = True
        except Exception:
            copied = False
    if not copied:
        subprocess.run([
            'ffmpeg', '-y', '-i', src,
            '-c:v', 'libx264', '-profile:v', 'high', '-pix_fmt', 'yuv420p',
            '-crf', '18', '-preset', 'fast',
            '-c:a', 'aac', '-b:a', '192k', '-ar', '44100',
            '-movflags', '+faststart', out_path
        ], check=True, capture_output=True)
    if os.path.exists(src):
        os.remove(src)


def ensure_jpg(src, out_path):
    ext = os.path.splitext(src)[1].lower()
    if ext in ('.jpg', '.jpeg', '.png'):
        shutil.copy2(src, out_path)
    else:
        subprocess.run(['ffmpeg', '-y', '-i', src, '-q:v', '2', out_path], check=True, capture_output=True)


# ========== فحص المصادر ==========
def check_yt_channel(channel_url, include_shorts=True, shorts_only=True, limit=5):
    base = channel_url.strip().rstrip('/')
    if not base:
        return []
    for suffix in ('/videos', '/shorts', '/streams'):
        if base.endswith(suffix):
            base = base[:-len(suffix)]
            break
    if shorts_only:
        targets = [base + '/shorts']
    else:
        targets = [base + '/videos']
        if include_shorts:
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
                is_shorts_tab = turl.endswith('/shorts')
                vurl = e.get('url') or (f'[https://www.youtube.com/shorts/](https://www.youtube.com/shorts/){vid}' if is_shorts_tab else f'[https://www.youtube.com/watch?v=](https://www.youtube.com/watch?v=){vid}')
                if not vurl.startswith('http'):
                    vurl = f'[https://www.youtube.com/shorts/](https://www.youtube.com/shorts/){vid}' if is_shorts_tab else f'[https://www.youtube.com/watch?v=](https://www.youtube.com/watch?v=){vid}'
                found.append({'id': f'yt:{vid}', 'url': vurl, 'kind': 'youtube', 'title': e.get('title') or vid})
        except Exception as e:
            print(f'[WARN] YT check failed for {turl}: {e}')
    return found


def check_ig_account(username, want_posts=True, want_stories=False, limit=5):
    user = normalize_ig_username(username)
    if not user:
        return []
    found, seen_local = [], set()
    cf = get_ig_cookie()
    if cf:
        print(f'[INFO] IG cookie loaded for {user}: {os.path.getsize(cf)} bytes ({os.path.basename(cf)})')
    else:
        print(f'[WARN] IG cookie MISSING for {user}! Stories and most IG requests will fail.')

    def dump(target_url, default_kind, max_items):
        cmd = ['gallery-dl', '-j', '--range', f'1-{max_items}']
        if cf:
            cmd += ['--cookies', cf]
        cmd.append(target_url)
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
        except Exception as e:
            print(f'[WARN] IG check timeout ({target_url}): {e}')
            return
        raw = (res.stdout or '').strip()
        err = (res.stderr or '').strip()
        if not raw:
            print(f'[WARN] IG empty output ({target_url}) rc={res.returncode} stderr={err[:250]}')
            return
        try:
            data = json.loads(raw)
        except Exception as e:
            print(f'[WARN] IG JSON parse error ({target_url}): {e} | head={raw[:180]}')
            return
        if not isinstance(data, list):
            print(f'[WARN] IG unexpected JSON type ({target_url}): {type(data).__name__}')
            return
        before = len(found)
        for entry in data:
            if not isinstance(entry, list) or len(entry) < 2:
                continue
            meta = entry[-1] if isinstance(entry[-1], dict) else {}
            if default_kind == 'ig_story':
                mid = str(meta.get('media_id') or meta.get('post_id') or meta.get('id') or '')
                if not mid:
                    continue
                uid = f'igs:{mid}'
                if uid in seen_local:
                    continue
                seen_local.add(uid)
                surl = meta.get('post_url') or f'[https://www.instagram.com/stories/](https://www.instagram.com/stories/){user}/{mid}/'
                found.append({'id': uid, 'url': surl, 'kind': 'ig_story', 'title': f'ستوري {user}'})
            else:
                sc = meta.get('post_shortcode') or meta.get('shortcode') or meta.get('post_id') or ''
                if not sc:
                    continue
                uid = f'igp:{sc}'
                if uid in seen_local:
                    continue
                seen_local.add(uid)
                purl = meta.get('post_url') or f'[https://www.instagram.com/p/](https://www.instagram.com/p/){sc}/'
                kind = 'ig_reel' if default_kind == 'ig_reel' else classify_url(purl)
                found.append({'id': uid, 'url': purl, 'kind': kind,
                              'title': (meta.get('description') or f'منشور {user}')[:60]})
        added = len(found) - before
        print(f'[INFO] IG {default_kind} ({target_url}): parsed {len(data)} entries, {added} unique item(s).')
        if added == 0 and data:
            print(f'[WARN] IG sample ({target_url}): {str(data[0])[:260]}')
        if err and added == 0:
            print(f'[WARN] IG stderr ({target_url}): {err[:250]}')

    if want_posts:
        dump(f'[https://www.instagram.com/](https://www.instagram.com/){user}/posts/', 'ig_post', limit)
        dump(f'[https://www.instagram.com/](https://www.instagram.com/){user}/reels/', 'ig_reel', limit)
    if want_stories:
        dump(f'[https://www.instagram.com/stories/](https://www.instagram.com/stories/){user}/', 'ig_story', 10)
    return found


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
                    if '/shorts/' not in url and (dur > 185 or (w and h and w > h)):
                        return False, 'not_a_short', None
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


def download_ig(url, kind):
    clean_dir(TMP_VID)
    clean_dir(TMP_IG)
    cf = get_ig_cookie()

    def try_ytdlp():
        opts = {
            'outtmpl': os.path.join(TMP_VID, 'video.%(ext)s'),
            'format': 'bv*[vcodec^=avc1]+ba[acodec^=mp4a]/b[ext=mp4]/bv*+ba/b',
            'merge_output_format': 'mp4',
            'quiet': True,
            'no_warnings': True,
        }
        if cf:
            opts['cookiefile'] = cf
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=True)
            vids = glob.glob(os.path.join(TMP_VID, 'video.*'))
            if vids:
                out_mp4 = os.path.join(TMP_VID, 'final.mp4')
                convert_video(vids[0], out_mp4)
                title, desc = make_caption_title(info.get('description') or info.get('title'), 'ريلز إنستغرام')
                mtype = 'story_video' if kind == 'ig_story' else 'video'
                return True, '', {
                    'media_type': mtype,
                    'paths': [out_mp4],
                    'title': title,
                    'description': desc,
                    'prepend_title': False,
                }
        except Exception as e:
            print(f'     [WARN] IG yt-dlp failed: {str(e)[:200]}')
            clean_dir(TMP_VID)
        return False, 'ig_ytdlp_failed', None

    if kind == 'ig_reel':
        ok, err, data = try_ytdlp()
        if ok:
            return True, '', data

    cmd = ['gallery-dl', '-d', TMP_IG, '--write-metadata', '--no-mtime']
    if cf:
        cmd += ['--cookies', cf]
    cmd.append(url)
    res = subprocess.run(cmd, capture_output=True, text=True)
    files, caption = [], ''
    for root, _, fnames in os.walk(TMP_IG):
        for fn in sorted(fnames):
            full = os.path.join(root, fn)
            ext = os.path.splitext(fn)[1].lower()
            if ext == '.json' and not caption:
                try:
                    with open(full, 'r', encoding='utf-8') as jf:
                        meta = json.load(jf)
                    caption = meta.get('description') or meta.get('caption') or ''
                except Exception:
                    pass
            elif ext in IMG_EXTS or ext in VID_EXTS:
                files.append(full)
    files.sort()
    if not files:
        if kind == 'ig_story':
            ok, err, data = try_ytdlp()
            return ok, err, data
        err_lines = (res.stderr or res.stdout or '').strip().splitlines()
        return False, (err_lines[-1][:120] if err_lines else 'no_media_found'), None

    photos, videos = [], []
    for k, fp in enumerate(files, 1):
        ext = os.path.splitext(fp)[1].lower()
        if ext in IMG_EXTS:
            out_ext = ext if ext in ('.jpg', '.jpeg', '.png') else '.jpg'
            out_p = os.path.join(TMP_VID, f'img_{k}{out_ext}')
            ensure_jpg(fp, out_p)
            photos.append(out_p)
        elif ext in VID_EXTS:
            out_v = os.path.join(TMP_VID, f'vid_{k}.mp4')
            convert_video(fp, out_v)
            videos.append(out_v)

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
    if videos and not photos:
        return True, '', {
            'media_type': 'video',
            'paths': videos,
            'title': title,
            'description': desc,
            'prepend_title': False,
        }
    return True, '', {
        'media_type': 'photos',
        'paths': photos,
        'extra_videos': videos,
        'title': title,
        'description': desc,
        'prepend_title': False,
    }


# ========== النشر على فيسبوك ==========
def publish_video(page_id, token, path, title, description, prepend_title=True):
    if not os.path.exists(path):
        return False, None, f'file_not_found: {path}'
    file_size = os.path.getsize(path)
    size_mb = file_size / (1024 * 1024)
    print(f'     -> Uploading video to Facebook ({size_mb:.1f} MB, chunked)...')
    full_desc = ((title + '\n\n' + description).strip() if prepend_title else (description or title).strip())
    endpoint = f'{GRAPH_VIDEO}/{page_id}/videos'

    # 1) Start upload session
    start_res = safe_json(requests.post(
        endpoint,
        data={'access_token': token, 'upload_phase': 'start', 'file_size': str(file_size)},
        timeout=120,
    ))
    session_id = start_res.get('upload_session_id')
    vid = start_res.get('video_id')
    if not session_id or not vid:
        return False, None, f'chunk_start_failed: {start_res}'

    # 2) Transfer in chunks
    start_off = int(start_res.get('start_offset', 0))
    end_off = int(start_res.get('end_offset', min(file_size, 8 * 1024 * 1024)))
    with open(path, 'rb') as f:
        while start_off < file_size:
            f.seek(start_off)
            chunk = f.read(max(1, end_off - start_off))
            tr = safe_json(requests.post(
                endpoint,
                data={
                    'access_token': token,
                    'upload_phase': 'transfer',
                    'upload_session_id': session_id,
                    'start_offset': str(start_off),
                },
                files={'video_file_chunk': ('chunk.mp4', chunk, 'application/octet-stream')},
                timeout=300,
            ))
            if 'start_offset' not in tr or 'end_offset' not in tr:
                return False, None, f'chunk_transfer_failed: {tr}'
            new_start = int(tr['start_offset'])
            new_end = int(tr['end_offset'])
            if new_start == start_off and new_end == end_off:
                break
            start_off, end_off = new_start, new_end

    # 3) Finish & publish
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
        return False, None, f'chunk_finish_failed: {fin}'

    link = f'[https://www.facebook.com/](https://www.facebook.com/){vid}'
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
        return True, f"[https://www.facebook.com/](https://www.facebook.com/){res.get('post_id') or res['id']}", ''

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
    return True, f"[https://www.facebook.com/](https://www.facebook.com/){res['id']}", ''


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
    return True, f'[https://www.facebook.com/](https://www.facebook.com/){page_id}', ''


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
    return True, f'[https://www.facebook.com/](https://www.facebook.com/){page_id}', ''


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

        page_seen = set(seen.get(page_name, []))
        is_first = page_name not in seen
        shorts_only = bool(pcfg.get('yt_shorts_only', True))

        candidates = []
        if yt_url:
            candidates.extend(check_yt_channel(
                yt_url,
                include_shorts=bool(pcfg.get('yt_shorts', True)),
                shorts_only=shorts_only,
                limit=max_check,
            ))
        if ig_user:
            candidates.extend(check_ig_account(
                ig_user,
                want_posts=bool(pcfg.get('ig_posts', True)),
                want_stories=bool(pcfg.get('ig_stories', False)),
                limit=max_check,
            ))

        if is_first and skip_old:
            for c in candidates:
                page_seen.add(c['id'])
            seen[page_name] = sorted(page_seen)[-500:]
            save_json(SEEN_PATH, seen)
            print(f'[INIT] Recorded {len(candidates)} existing items for {page_name}. Will publish only new ones.')
            continue

        new_items = [c for c in candidates if c['id'] not in page_seen]
        print(f'[INFO] {page_name}: {len(new_items)} new item(s) found.')

        for item in reversed(new_items):
            print(f"  -> Processing {item['kind']}: {item['url']}")
            ok_dl, err_dl, data = (
                download_yt(item['url'], shorts_only=shorts_only)
                if item['kind'] == 'youtube'
                else download_ig(item['url'], item['kind'])
            )
            if not ok_dl:
                print(f'     [ERR] Download failed: {err_dl}')
                continue

            mtype = data['media_type']
            ok_pub, link, err_pub = False, None, ''
            try:
                if mtype == 'video':
                    ok_pub, link, err_pub = publish_video(
                        page_id, token, data['paths'][0], data['title'],
                        data['description'], data.get('prepend_title', True)
                    )
                elif mtype == 'photos':
                    ok_pub, link, err_pub = publish_photos(page_id, token, data['paths'], data['description'])
                elif mtype == 'story_video':
                    ok_pub, link, err_pub = publish_video_story(page_id, token, data['paths'][0])
                elif mtype == 'story':
                    s_ok = 0
                    for skind, spath in data['story_items']:
                        ok1, link1, err1 = (
                            publish_photo_story(page_id, token, spath)
                            if skind == 'photo'
                            else publish_video_story(page_id, token, spath)
                        )
                        if ok1:
                            s_ok += 1
                            link = link1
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
                print(f'     [OK] Published: {link}')
                page_seen.add(item['id'])
                seen[page_name] = sorted(page_seen)[-500:]
                save_json(SEEN_PATH, seen)
                send_email(
                    email_on,
                    f"تم النشر تلقائياً ({page_name}): {data['title']}",
                    f"الصفحة:\n{page_name}\n\nالعنوان:\n{data['title']}\n\nالوصف:\n{data['description']}\n\nرابط فيسبوك:\n{link}{tt_note}\n\nالرابط الأصلي:\n{item['url']}"
                )
            else:
                print(f'     [ERR] Publish failed: {err_pub[:300]}')

        if page_name not in seen:
            seen[page_name] = sorted(page_seen)[-500:]
            save_json(SEEN_PATH, seen)


if __name__ == '__main__':
    main()
