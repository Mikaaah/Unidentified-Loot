"""Publish the unmodified pack once. Never extract or execute contents of the upload."""
import base64, ctypes, ctypes.util, hashlib, io, json, os, re, sys, time, urllib.error, urllib.request, uuid, zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SPEC = json.loads((HERE / "request.json").read_text())
PROJECT = 547038
NAME = 'TNK3 - Beyond the Forge-v1.2.0.zip'
SHA = '05c0f732a4b0674441d78d24c6278043211dea58af98244f065f677940dd6989'
LINK = 'https://mikaaah.github.io/TownsAndKingdoms/releases/1-2-0/'
REPO = "Mikaaah/Unidentified-Loot"
BRANCH = "publish/tnk3-curseforge-1.2.0"
TMP = Path(os.environ["RUNNER_TEMP"])
KEY, PACK = TMP / "tnk3-transfer.secret", TMP / "tnk3-package.zip"
CF = "https://minecraft.curseforge.com"
API = "https://api.github.com/repos/" + REPO
TOKEN = os.environ.get("CURSEFORGE_TOKEN", "")
RECEIPT = Path("curseforge-upload-receipt.json")
if os.environ["GITHUB_REPOSITORY"] != REPO or os.environ["GITHUB_REF"] != 'refs/heads/' + BRANCH:
    raise RuntimeError("Unexpected repository or branch")
if (SPEC['filename'], SPEC['project_id'], SPEC['sha256'], SPEC['changelog'], SPEC['version'], SPEC['bytes'],
        SPEC['release_type'], SPEC['game_versions']) != (NAME, PROJECT, SHA, LINK, 'v1.2.0', 116366211, 'release', ['1.21.1','NeoForge']):
    raise RuntimeError("Release identity mismatch")
def save(status, **extra):
    RECEIPT.write_text(json.dumps({**SPEC, "status":status, **extra}, indent=2))
    print("TNK3", status, json.dumps(extra), flush=True)

def request_json(url, *, authenticated=False, body=None, content_type=None):
    headers = {'Accept':'application/json', 'User-Agent':'Towns-and-Kingdoms-3/1.2.0'}
    if authenticated:
        if not TOKEN or not url.startswith(CF+'/api/'):
            raise RuntimeError("CurseForge credential or destination missing")
        headers['X-Api-Token'] = TOKEN
    if content_type:
        headers['Content-Type'] = content_type
    req = urllib.request.Request(url, data=body, headers=headers, method='POST' if body is not None else 'GET')
    with urllib.request.urlopen(req, timeout=300) as response:
        return json.load(response)

def version_id(versions, name):
    matches = [v for v in versions if v.get('name', '').casefold() == name.casefold()]
    ids = {int(v['id']) for v in matches}
    if len(ids) > 1:
        native = [v for v in matches if 'apiVersion' in v and v['apiVersion'] is None]
        if len({int(v['id']) for v in native}) == 1:
            return int(native[0]['id'])
    if len(ids) != 1:
        detail = [{k: v.get(k) for k in ('id', 'name', 'apiVersion', 'gameVersionTypeID')} for v in matches]
        raise RuntimeError('CurseForge version is missing or ambiguous: ' + name + '; candidates=' + json.dumps(detail))
    return ids.pop()


def existing():
    data=request_json("https://www.curseforge.com/api/v1/mods/547038/files?pageSize=50&index=0")
    rows=data['data'] if isinstance(data,dict) else data
    if not isinstance(rows,list) or not rows:
        raise RuntimeError("Public release lookup could not be verified")
    print("Recent pack files",[(x.get("id"),x.get("fileName")) for x in rows[:4]],flush=True)
    for row in rows:
        if row.get('id')==10305856:
            print("Previous pack size and SHA1",row.get("fileLength"), [h.get("value") for h in row.get("hashes",[]) if h.get("algo")==1],flush=True)
        for k in ("fileName","displayName"):
            title=str(row.get(k,'')).lower()
            if re.search(r'(?<![0-9])1[.]2[.]0(?![.][0-9]|[0-9])',title) and 'server' not in title:
                save("already_present",file_id=int(row['id']),filename=row.get("fileName"),file_length=row.get("fileLength"))
                return True
    return False

def sodium():
    lib=ctypes.CDLL(ctypes.util.find_library("sodium") or "libsodium.so.23")
    if lib.sodium_init()<0 or lib.crypto_box_sealbytes()!=48:
        raise RuntimeError("libsodium unavailable")
    return lib

def prepare():
    if existing():
        return
    lib=sodium()
    pk,sk=ctypes.create_string_buffer(32),ctypes.create_string_buffer(32)
    if lib.crypto_box_keypair(pk,sk)!=0:
        raise RuntimeError("Transfer key creation failed")
    with os.fdopen(os.open(KEY, os.O_CREAT|os.O_EXCL|os.O_WRONLY, 0o600),"wb") as target:
        target.write(sk.raw)
    Path('transfer-public.txt').write_text(pk.raw.hex())
    with open(os.environ["GITHUB_OUTPUT"],'a') as f:
        print("public="+pk.raw.hex(),file=f)
    save('ready_for_transfer')

def get_git(url):
    headers={'User-Agent':'TNK3-publisher','Accept':'application/vnd.github+json',
             'Authorization':'Bearer '+os.environ['GH_TOKEN']}
    with urllib.request.urlopen(urllib.request.Request(url,headers=headers),timeout=65) as r:
        return json.load(r)

def verified(payload):
    if len(payload)!=SPEC['bytes'] or hashlib.sha256(payload).hexdigest()!=SHA:
        raise RuntimeError("Original byte count or SHA-256 mismatch")
    with zipfile.ZipFile(io.BytesIO(payload)) as z:
        if z.testzip() or z.namelist().count("manifest.json")!=1:
            raise RuntimeError("Bad archive")
        m=json.loads(z.read('manifest.json'))
        if (m['name'],m['version'],m['manifestType'],m['minecraft']['version'])!=('Towns & Kingdoms - Beyond the Forge','v1.2.0','minecraftModpack','1.21.1'):
            raise RuntimeError("Bad pack manifest")
        if not any(x.get('primary') and x['id']=='neoforge-21.1.267' for x in m['minecraft']['modLoaders']):
            raise RuntimeError("Bad mod loader")
    print("ORIGINAL_ZIP_VERIFIED",len(payload),SHA,flush=True)

def receive():
    lib=sodium()
    pk=bytes.fromhex(Path('transfer-public.txt').read_text())
    sk=KEY.read_bytes()
    if len(pk)!=32 or len(sk)!=32:
        raise RuntimeError("Missing transfer keys")
    index=API+'/contents/.github/publish/tnk3-1.2.0/transfer-'+pk.hex()+'.json?ref='+BRANCH
    for _ in range(160):
        try:
            parts=json.loads(base64.b64decode(get_git(index)['content']))
            break
        except urllib.error.HTTPError as err:
            if err.code not in (404,502,503,504):
                raise
            time.sleep(6)
    else:
        raise RuntimeError("Transfer timed out")
    if not (1<=len(parts)<=160 and all(re.fullmatch('[a-f0-9]{40}',sha) for sha in parts)):
        raise RuntimeError("Invalid transfer manifest")
    def fetch(sha):
        for retry in range(4):
            try:
                data=base64.b64decode(get_git(API+'/git/blobs/'+sha)['content'])
                if len(data)<49 or len(data)>20000000:
                    raise RuntimeError("Invalid transfer length")
                msg=ctypes.create_string_buffer(len(data)-48)
                if lib.crypto_box_seal_open(msg,data,ctypes.c_ulonglong(len(data)),pk,sk)!=0:
                    raise RuntimeError("Transfer verification failed")
                return msg.raw
            except (urllib.error.URLError,TimeoutError) as err:
                if retry==3: raise
                time.sleep(3*(retry+1))
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=4) as pool:
        payload=b''.join(pool.map(fetch,parts))
    verified(payload)
    PACK.write_bytes(payload)
    KEY.unlink()
    save('verified')

def publish():
    payload=PACK.read_bytes()
    verified(payload)
    if existing():
        return
    versions=request_json(CF+'/api/game/versions',authenticated=True)
    if isinstance(versions,dict):
        versions=versions['data']
    selected=[version_id(versions,label) for label in SPEC['game_versions']]
    metadata={'displayName':NAME,'releaseType':'release','changelogType':'html',
              'changelog':'<a href="'+LINK+'">'+LINK+'</a>',
              'gameVersions':selected,'isMarkedForManualRelease':False}
    boundary='tnk3-'+uuid.uuid4().hex
    body=(f'--{boundary}\r\nContent-Disposition: form-data; name="metadata"\r\nContent-Type: application/json\r\n\r\n'.encode()
          +json.dumps(metadata).encode()
          +f'\r\n--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{NAME}"\r\nContent-Type: application/zip\r\n\r\n'.encode()
          +payload+f'\r\n--{boundary}--\r\n'.encode())
    save('uploading',game_version_ids=selected)
    try:
        result=request_json(CF+'/api/projects/547038/upload-file',authenticated=True,
                            body=body,content_type='multipart/form-data; boundary='+boundary)
        fid=int(result['id'])
    except urllib.error.HTTPError as error:
        detail=error.read().decode(errors='replace').replace(TOKEN,'[REDACTED]')[:750] if TOKEN else ''
        save('rejected' if 400<=error.code<500 else 'uncertain',http_status=error.code,detail=detail)
        raise
    except Exception as error:
        save('uncertain',error=type(error).__name__)
        raise
    save("uploaded",file_id=fid,url='https://www.curseforge.com/minecraft/modpacks/towns-kingdoms/files/'+str(fid))

if __name__=="__main__":
    {"prepare":prepare,"receive":receive,"publish":publish}[sys.argv[1]]()
