"""R4 审核规则：Prompt、输入指纹、模型调用与结果校验。"""
from __future__ import annotations

import hashlib
import json
import os
import re
from bridge.remote_job import model_payload, parse_json_response
from . import screening, screening_legacy
import socket
import zipfile
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import Request, urlopen
from urllib.error import URLError

HERE = Path(__file__).resolve().parents[1]
ARCHIVE = Path(os.environ.get('DEMO_ARCHIVE', HERE / 'archive'))
COMMON_PROMPT_FILE = HERE / 'prompts' / 'common.txt'
SERVICE_RULES_FILE = HERE / 'prompts' / 'service_rules.json'
CONFIG_FILE = Path(os.environ.get('DEMO_CONFIG', HERE / 'config.json'))

LEGACY_ALLOWED_ENUMS = {
    'elder_identity.status': {'已验证', '无法验证', '存在明确不一致'},
    'service_relevance.level': {'明显相关', '部分相关', '无法核验', '明显矛盾'},
    'photo_authenticity.status': {'发现可见篡改迹象', '未见可见篡改迹象', '无法判断'},
    'scene_relation.level': {'同一可识别区域', '可能同一住所', '存在明显场景差异', '无法确认'},
    'visual_screening_status': {'暂未发现明显疑点', '发现疑点，建议人工复核', '证据不足'},
    'service_evidence_sufficiency.level': {'有直接服务证据', '有部分服务证据', '缺少关键服务证据', '无法核验'},
}
ALLOWED_ENUMS = {
    'elder_identity.status': {'无法验证'},
    'photo_authenticity.status': {'发现可见篡改迹象', '未见可见篡改迹象', '无法判断'},
    'scene_assessment.relation_level': {'同一可识别区域', '可能同一住所', '存在明显场景差异', '无法确认'},
    'scene_assessment.change_level': {'明确可比变化', '局部变化', '缺乏直接对照', '无法判断'},
    'service_assessment.level': {'有明确服务证据', '有部分服务线索', '仅有弱关联线索', '未见服务相关线索', '无法判断'},
    'review_summary.status': {'暂未发现明显疑点', '发现疑点，建议人工复核', '证据不足'},
}

DEFAULT_CONFIG = {
    'executor': 'auto',
    'api_url': 'http://127.0.0.1:8001/v1/chat/completions',
    'model': 'Qwen4-35B-A3B',
    'api_key_env': 'VLLM_API_KEY',
    'api_key_file': '',
    'request_timeout': 300,
    'max_tokens': 2600,
    'scan_seconds': 5,
    'quiet_seconds': 30,
    'bridge': {
        'enabled': False,
        'workspace': '',
        'device': '',
        'remote_dir': '',
        'api_key_file': '',
        'timeout_seconds': 900,
    },
}

_config_cache = {'mtime': None, 'value': None}


def load_config() -> dict:
    data = json.loads(json.dumps(DEFAULT_CONFIG))
    if CONFIG_FILE.exists():
        mtime = CONFIG_FILE.stat().st_mtime
        if _config_cache['mtime'] != mtime:
            user = json.loads(CONFIG_FILE.read_text(encoding='utf-8'))
            for key, value in user.items():
                if key == 'bridge' and isinstance(value, dict):
                    data['bridge'].update(value)
                else:
                    data[key] = value
            _config_cache.update(mtime=mtime, value=data)
        else:
            data = _config_cache['value']
    for env, key in (('AUDIT_API_URL', 'api_url'), ('AUDIT_MODEL', 'model'), ('AUDIT_EXECUTOR', 'executor')):
        if os.environ.get(env):
            data[key] = os.environ[env]
    return data


# 只选择受控规则，原始类别仍作为结构化数据传入。
PREVIOUS_V4_SHA = '002b75a321b8573f0fce1196a2c5cc1b48529ea43ad242984f16f924237bd5fc'
def prompt_sha(category: str = '') -> str:
    return hashlib.sha256(build_prompt(category).encode('utf-8')).hexdigest()[:16]


# Frozen category recipe at cd3e9508, before relevance had its own basis.
# Bound receipts require all 64 characters. Saved versions retain the original 16.
EVIDENCE_REVISION = 'audit-v7-consolidated-r1'
CURRENT_OUTPUT_VERSION = screening.VERSION
SERVICE_NAMES = (
    '上门探访（社区居家）',
    '代购（社区居家）',
    '信息采集（社区居家）',
    '健康监测（社区居家）',
    '全日托养（社区养老）',
    '其他服务（社区养老）',
    '助洁服务（社区居家）',
    '区补清洁卫生服务',
    '康复护理（社区养老）',
    '日间托养（社区养老）',
    '清洁卫生服务',
    '高层建筑玻璃清洁',
)
_CATEGORY_R1 = {
    '上门探访': '13a0c0e23a7e05b6e38d47a7bf4a62ead4ffe35033b6da432dcb23c5d17954a0',
    '清洁卫生服务': 'e802a2facedea464275834ef280b031724a9d8c89d249a2a007495bfde8d66fb',
    '区补清洁卫生服务': 'e802a2facedea464275834ef280b031724a9d8c89d249a2a007495bfde8d66fb',
    '助洁服务': 'e802a2facedea464275834ef280b031724a9d8c89d249a2a007495bfde8d66fb',
    '清洁': 'e802a2facedea464275834ef280b031724a9d8c89d249a2a007495bfde8d66fb',
    '高层建筑玻璃清洁': '90c5c0dc28544c3e94ece944c4c629f58716d48c39724fe53b0fc7534824f84a',
    '康复护理': '3a86eafa1be8cba153a2e1b5a16ba2e1136dc10a7d20985d1b31d7ae9ade45f9',
    '全日托养': '9bbd9a825740a3f5c45f885914a8ad3bb1c1363dd60aac541e537eea32ab71c0',
    '日间托养': 'a677116c34338c5632d575edcb8e87ed4de0e68888cf388127d22c58d5f8868c',
    '信息采集': '03b54f80ac5edb650449e05824e76191a9ae7af2476b71f9dec54a768a324f7a',
    '代购': '544936583f237aaefc9afc937c761926bf214d799a045d50d5be7d1f698f98cb',
    '健康监测': '5066c157e55b153003081c7edeb0b774f8c1a6581a7374273bcb62f2e7e9e545',
    '': '4e2f2b048313ebe2ba75bb1d377ca8930562fde224ebc4676bdba2313647fdd8',
}

_CATEGORY_R2 = {
    '': 'd5417744c8ed9784932094cd60a76e86827a673f166d99871ba1358685f1e3bb',
    '上门探访': '39d5e8295fd626d0fcdc7d6c958b8ccf135bfbf45e23dd5ec006154a02356516',
    '代购': '6a05423acb5aacb7da0c16ab388204629ac295668d4804a39ab38ef02a717219',
    '信息采集': '81cc1b5fd61648233e049cff0f1b2d46d4495460c04b075e661ac5c6b681472b',
    '健康监测': '9edb9ff46a9f980bec90b869251d704b414549da1fd0509018946cf6cdcd627a',
    '全日托养': 'a65c78257aa65d8c28031b874b4e8c39c9a1e004d1e78f7e95c1ec85c5f0f4fb',
    '其他服务': 'd5417744c8ed9784932094cd60a76e86827a673f166d99871ba1358685f1e3bb',
    '助洁服务': 'fb356c1c924a043678921da7368f11dfe0d0aac8a9ab7dda98e3fc5192eb3843',
    '区补清洁卫生服务': 'fb356c1c924a043678921da7368f11dfe0d0aac8a9ab7dda98e3fc5192eb3843',
    '康复护理': 'e9ece49ab7c324183e294e57a78534527132d919aac0f5508c7cfb5a24f649f2',
    '日间托养': '7d94de3fbdc61ca590f0cacddd3861140b0b50de461643d32460caeaa35f4d8d',
    '清洁': 'fb356c1c924a043678921da7368f11dfe0d0aac8a9ab7dda98e3fc5192eb3843',
    '清洁卫生服务': 'fb356c1c924a043678921da7368f11dfe0d0aac8a9ab7dda98e3fc5192eb3843',
    '高层建筑玻璃清洁': '01863a7b01fcac1d317e23fa753e00493c8fddf3efe0a7566ed651a4e63c5710',
}

_CATEGORY_R3 = {
    '上门探访': ('home_visit.txt', '26222d799702ae73a3149d3ffeee6d025d64625cc3437944cb82e881628da5d7', '42b752d192ba147d8f7822892f28fa3c873f83a6f05c191954cb881b8224ce0f'),
    '代购': ('purchase_service.txt', 'a29b19865faff6b7024762c7d20cdd4770fb117ccab78af1a96de6d067fef5cb', 'ed638ccd7971b3fd9ff49c79bb880c29a46bc169a0038e85415a5205f1c9f8e6'),
    '信息采集': ('information_collection.txt', 'c770a04df2a981bfd995bbe86c77e0019086eabfd47c08790c010ab74eb9c65e', '26154b3e95f1715758967af836a8ba38f613682916268677f46cf5331d0c763f'),
    '健康监测': ('health_monitoring.txt', 'd3e2c7aca34b5e88cab6ccf6e377c54fdaf97494e000e14176c95f803a1c58a5', '7053f67d575ec2299d633831325d0f685221c468352805b7b3833f1d4b947857'),
    '全日托养': ('full_day_care.txt', '5ae8ed0200760e7e2d615a2c98a75b7acb391cedd436eb1ee3f517ba1255feca', '9407d3e3d9b166e80c058c15a31cadea9271efa631580510a21fc9e80a92fbed'),
    '其他服务': ('other_service.txt', '02c4c1efb13aff3dc93a6465ad9513949a8a88ca7541da03a9f5a199d875f138', '73b4b0280518df180f90bd56ed2823a605af4b164a7296f69fe512d5dc81e8d7'),
    '助洁服务': ('cleaning_assistance.txt', '92e32f30eabbdf8dbf0889b6cff45f040c267721c5ed52d827a9173a9eb0fc67', '2acf68cc1c1cab4ba06d929db4fffbc6218b723a4b1d8f9f3c07cfef3f3b9353'),
    '区补清洁卫生服务': ('subsidized_cleaning.txt', '4b10810c11d07f0cf3b9c62836c56c35ae21c871df809a3673038fa9b764dfba', '29c8faf1ec57b6ee27cf313f9f078410115b700d7f02835c25c20789c599e36e'),
    '康复护理': ('rehabilitation_care.txt', '06484cde6f3a070d338f38166b8c054b6eef3159997a0ad91de381f3c4449c30', 'edc870edb184e6060a0bb0e05041ca0991a7fbca121d61b01900056557595dc0'),
    '日间托养': ('day_care.txt', '1cb2ad14bcbf156140dad1eb9061fffec90cd01984ee772a9500bd3659a6881f', 'de0dd1ba52ab86af228f5a208d4145ea8fdb537a6c46c7f93d28383c415abab9'),
    '清洁卫生服务': ('cleaning_service.txt', '166eeea7836b4d7ebd76c5d7716d198f73efc34f27205719ccd8db114a80481a', '84d6a843d5c11fb5d58c27b53fbda16bed45ae60af7fd5963fecabd075cb20a0'),
    '高层建筑玻璃清洁': ('high_rise_window_cleaning.txt', 'e62cff6be728573e3cd6e38ee373dd88b2ceeea9a2fd5d8b8b90be5085125253', '828b0266572780d84bfb039fc207f7227042fdddf776f1a441c05702d3b42fd8'),
}

LEGACY_PROMPT_DIR = HERE / 'archive' / 'prompts' / 'legacy'
R3_CASE_GUARD = '执行口径：只凭能可靠归属于本次的可见证据给直接证据。普通到场或老人入镜、常备设备、长期使用床位本身不证明本次服务；缺少当次可辨联系（可核对时间、对象、用品用途或特异状态的相互印证等）只给部分或不足，不要求这些要素同时齐全。不把订单类别或编号当作约定服务明细；若现有输入未明确提供实际约定范围或完成要求，不以猜测范围、缺照片或缺完成证明报明确冲突。照片可核对本单发生不等于核实身份、完成程度、时长或全程。'

def _category_key(category: str) -> str:
    key = (category or '').strip().replace('(', '（').replace(')', '）')
    for suffix in ('（社区居家）', '（社区养老）'):
        if key.endswith(suffix):
            key = key[:-len(suffix)].strip()
            break
    if key == '高层玻璃清洁':
        key = '高层建筑玻璃清洁'
    return key


def previous_category_sha(category: str) -> str:
    return _CATEGORY_R1.get(_category_key(category), _CATEGORY_R1[''])


# First unified V7 releases. Preserve receipt recovery and material deduplication.
_PREVIOUS_V7 = {
    '上门探访': '5731cd4b4bff4a3806870af0e3a30a2baa8aeaecc38a84a21b73bf46c9e7a747',
    '区补清洁卫生服务': '964cf72a6ed662d8046152fb158703649a5baf18156cb53286f256b36f8fd87d',
}


def previous_prompt_digests(category: str) -> tuple[str,...]:
    """Frozen prompt digests accepted only for historical task recovery and no-auto-duplicate checks."""
    key = _category_key(category)
    legacy_r3 = _CATEGORY_R3.get(key, _CATEGORY_R3['其他服务'])[2]
    digests = (previous_category_sha(category), _CATEGORY_R2.get(key, _CATEGORY_R2['']),
               legacy_r3, PREVIOUS_V4_SHA)
    if key in _PREVIOUS_V7:
        digests += (_PREVIOUS_V7[key],)
    return tuple(dict.fromkeys(digests))


def _r3_recipe(category: str):
    key = _category_key(category)
    if key == '清洁':
        key = '清洁卫生服务'
    return _CATEGORY_R3.get(key, _CATEGORY_R3['其他服务'])


def current_prompt_digest(category: str) -> str:
    return hashlib.sha256(build_prompt(category).encode('utf-8')).hexdigest()


def expected_output_version(category: str, prefix: str) -> str | None:
    previous = _PREVIOUS_V7.get(_category_key(category))
    if prefix == current_prompt_digest(category)[:16] or (previous and prefix == previous[:16]):
        return CURRENT_OUTPUT_VERSION
    if prefix in {sha[:16] for sha in previous_prompt_digests(category)}:
        return screening_legacy.VERSION
    return None


def aligned_prompt(category: str, prefix: str) -> bool:
    return expected_output_version(category, prefix) is not None


def r2_sha(category: str) -> str:
    """Return the frozen R2 digest; do not rebuild it with the current output schema."""
    key = _category_key(category)
    return _CATEGORY_R2.get(key, _CATEGORY_R2[''])


def historical_recipes(category):
    return previous_prompt_digests(category)


def recipe_label(category: str, version: dict) -> str:
    # Imported archive receipts do not reveal which prompt was originally used.
    if version.get('source') not in ('manual','auto','batch'):
        return '旧版'
    sha = version.get('prompt_sha')
    key = _category_key(category)
    legacy_r3 = _CATEGORY_R3.get(key, _CATEGORY_R3['其他服务'])[2][:16]
    if expected_output_version(category, sha) == CURRENT_OUTPUT_VERSION:
        return 'R3-统一'
    if sha == legacy_r3:
        return 'R3'
    if sha == _CATEGORY_R2.get(key, _CATEGORY_R2[''])[:16]:
        return 'R2'
    if sha == previous_category_sha(category)[:16]:
        return 'R1'
    return '旧版'


def category_version(category: str, version: dict) -> bool:
    return recipe_label(category, version) != '旧版'


_SERVICE_RULES_REQUIRED = {
    '上门探访','代购','信息采集','健康监测','全日托养','其他服务',
    '助洁服务','区补清洁卫生服务','康复护理','日间托养','清洁卫生服务','高层建筑玻璃清洁'
}
_prompt_cache = {'common_mtime':None,'rules_mtime':None,'common':None,'rules':None}


def _load_prompt_sources():
    common_mtime=COMMON_PROMPT_FILE.stat().st_mtime_ns
    rules_mtime=SERVICE_RULES_FILE.stat().st_mtime_ns
    if (_prompt_cache['common_mtime']!=common_mtime or
            _prompt_cache['rules_mtime']!=rules_mtime):
        common=COMMON_PROMPT_FILE.read_text(encoding='utf-8').strip()
        rules=json.loads(SERVICE_RULES_FILE.read_text(encoding='utf-8'))
        if not isinstance(rules,dict) or set(rules)!=_SERVICE_RULES_REQUIRED:
            raise ValueError('audit.v7 服务类别规则缺失或类别集合不匹配')
        if any(not isinstance(value,str) or not value.strip() for value in rules.values()):
            raise ValueError('audit.v7 服务类别规则存在空内容')
        _prompt_cache.update(common_mtime=common_mtime,rules_mtime=rules_mtime,
                                common=common,rules=rules)
    return _prompt_cache['common'],_prompt_cache['rules']


def _service_rule(rules, category):
    key = _category_key(category)
    return rules.get('清洁卫生服务' if key == '清洁' else key, rules['其他服务'])


def service_rule(category: str, *, receipt_sha=None) -> str:
    key = _category_key(category)
    # The first V7 release shared its rule text with the frozen R3 archive.
    if receipt_sha and key in _PREVIOUS_V7 and receipt_sha == _PREVIOUS_V7[key][:16]:
        filename, checksum, _ = _r3_recipe(category)
        try:
            text = (LEGACY_PROMPT_DIR / filename).read_text('utf8').strip()
        except OSError:
            return ''
        if hashlib.sha256(text.encode()).hexdigest() != checksum:
            return ''
        return text.split('【类别取证】', 1)[1].split('\n第一道门槛', 1)[0].strip()
    return _service_rule(_load_prompt_sources()[1], category)


def build_prompt(category: str) -> str:
    common, rules = _load_prompt_sources()
    if common.count('{service_rule}')!=1:
        raise ValueError('audit.v7 通用提示词必须且只能包含一个类别规则占位符')
    rule = _service_rule(rules, category)
    prompt=common.replace('{service_rule}','【类别取证】\\n'+rule)
    return prompt+chr(10)+screening.output_template()

def fingerprint(order: dict, photo_signature: list, config: dict, *, prompt_signature=None) -> str:
    payload = {
        'category': order['category'],
        'order': [order['start_time'], order['end_time'], order['address'], order['staff'], order['elder_code']],
        'photos': photo_signature,
        'prompt': prompt_signature or prompt_sha(order['category']),
        'model': config['model'],
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode('utf-8')
    return hashlib.sha256(raw).hexdigest()[:16]


def api_key(config: dict) -> str:
    value = os.environ.get(config.get('api_key_env') or 'VLLM_API_KEY', '').strip()
    if value:
        return value
    path = (config.get('api_key_file') or '').strip()
    if path and Path(path).exists():
        return Path(path).read_text(encoding='utf-8').strip().splitlines()[0].strip()
    raise RuntimeError('未配置 GB10 API Key（环境变量或 api_key_file）')


def api_reachable(config: dict, timeout: float = 1.0) -> bool:
    parsed = urlparse(config['api_url'])
    host = parsed.hostname
    port = parsed.port or (443 if parsed.scheme == 'https' else 80)
    if not host:
        return False
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


class RequestNotSentError(ConnectionError):
    """传输状态可证明 HTTP 请求尚未到达模型服务。"""


def parse_api_body(response: bytes) -> tuple[dict, str, dict]:
    try:
        body = json.loads(response.decode('utf-8'))
        raw = body['choices'][0]['message']['content']
    except (UnicodeDecodeError, json.JSONDecodeError, KeyError, IndexError, TypeError) as exc:
        error = ValueError('模型 API 已返回，但响应封装不符合约定')
        error.raw_text = response.decode('utf-8', 'replace')
        raise error from exc
    try:
        result = parse_json_response(raw)
    except (ValueError, TypeError) as exc:
        error = ValueError('模型返回的 JSON 不符合约定')
        error.raw_text = raw if isinstance(raw, str) else ''
        raise error from exc
    return result, raw, body.get('usage') or {}


def call_api(config: dict, key: str, prompt: str, order_id: str, start: list[Path], end: list[Path], *,
             category: str, on_stage=None, on_response=None) -> tuple[dict, str, dict]:
    payload = model_payload(config, prompt, order_id, category, {'开始': start, '结束': end})
    if config.get('json_mode') == 'audit.v7':
        from .v7_format import response_format
        payload['response_format'] = response_format(len(start), len(end))
    elif config.get('json_mode'):
        payload['response_format'] = {'type': 'json_object'}
    request = Request(
        config['api_url'],
        data=json.dumps(payload).encode('utf-8'),
        headers={'Authorization': f'Bearer {key}', 'Content-Type': 'application/json'},
    )
    try:
        if on_stage:
            on_stage('prepared')
            on_stage('sending')
        with urlopen(request, timeout=float(config.get('request_timeout', 300))) as response:
            raw_response = response.read()
    except URLError as exc:
        reason = exc.reason
        if isinstance(reason, (socket.gaierror, ConnectionRefusedError)):
            raise RequestNotSentError('连接未建立，请求未发送') from exc
        raise
    except (socket.gaierror, ConnectionRefusedError) as exc:
        raise RequestNotSentError('连接未建立，请求未发送') from exc
    if on_response:
        on_response(raw_response)
    if on_stage:
        on_stage('response_received')
    return parse_api_body(raw_response)


def validate_round4(data: dict, counts: dict | None = None, *, aligned=False, expected_version=None) -> list[str]:
    if not isinstance(data, dict):
        return ['模型响应不是对象']
    version = data.get('schema_version')
    if expected_version is not None and version != expected_version:
        return ['模型回执版本与原提示词版本不匹配']
    if counts is not None:
        if version == screening.VERSION:
            return screening.validate(data, counts, aligned=aligned)
        if version == screening_legacy.VERSION:
            return screening_legacy.validate(data, counts, aligned=aligned)
        return ['模型回执版本缺失或不受支持']

    # No-count mode is used only to inspect saved receipts and historical archives.
    if version in (screening.VERSION, screening_legacy.VERSION):
        observations = data.get('photo_observations')
        if not isinstance(observations, list):
            return ['逐图观察格式异常']
        inferred = {stage: sum(screening_legacy.obj(p).get('stage') == stage for p in observations)
                    for stage in ('开始', '结束')}
        validator = screening.validate if version == screening.VERSION else screening_legacy.validate
        return validator(data, inferred)
    if version is not None:
        return ['未知模型回执版本']

    # Very old schema-less archive entries remain inspectable; never use this path for live inference.
    errors: list[str] = []
    required = [
        'elder_identity', 'service_relevance', 'photo_authenticity', 'scene_relation',
        'visual_screening_status', 'service_evidence_sufficiency', 'people_summary', 'staff_presence',
        'observable_changes', 'rehabilitation_evidence', 'photo_observations', 'potential_flags',
        'evidence_gaps', 'human_review_recommendation',
    ]
    for key in required:
        if key not in data:
            errors.append(f'缺少字段: {key}')
    checks = [
        ('elder_identity.status', screening_legacy.obj(data.get('elder_identity')).get('status')),
        ('service_relevance.level', screening_legacy.obj(data.get('service_relevance')).get('level')),
        ('photo_authenticity.status', screening_legacy.obj(data.get('photo_authenticity')).get('status')),
        ('scene_relation.level', screening_legacy.obj(data.get('scene_relation')).get('level')),
        ('visual_screening_status', data.get('visual_screening_status')),
        ('service_evidence_sufficiency.level', screening_legacy.obj(data.get('service_evidence_sufficiency')).get('level')),
    ]
    for name, value in checks:
        if not isinstance(value, str) or value not in LEGACY_ALLOWED_ENUMS[name]:
            errors.append(f'枚举值非法 {name}={value!r}')
    return errors

def load_archive_results() -> dict[str, dict]:
    results: dict[str, dict] = {}
    for name in ('rehab_round4_review.zip', 'remaining35_round4.zip'):
        path = ARCHIVE / name
        if not path.exists():
            continue
        with zipfile.ZipFile(path) as source:
            for entry in source.namelist():
                filename = Path(entry).name
                if not re.fullmatch(r'DDBHCOM_[A-Za-z0-9]+\.json', filename):
                    continue
                results[filename[:-5]] = json.loads(source.read(entry).decode('utf-8-sig'))
    return results
