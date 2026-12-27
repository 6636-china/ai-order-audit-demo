"""Synthetic standalone checks. Add --browser to exercise index.html in headless Edge."""
import json
import os
import shutil
import socket
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch
from urllib.request import build_opener, ProxyHandler

import uvicorn
from openpyxl import Workbook
from PIL import Image
from test_support import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
CATEGORY = '代办（社区居家）'


def excel(path, headers, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    book = Workbook()
    book.active.append(headers)
    for row in rows:
        book.active.append(row)
    book.save(path)
    book.close()
    return path


def package(folder, ids):
    excel(folder / '服务订单详情.xlsx', ['订单号', '被服务人编码', '服务类别', '服务地址',
          '执行人编码', '执行人姓名', '服务开始时间', '服务结束时间'],
          [[oid, oid, CATEGORY, '合成路1号', 'EMP001', '合成员工' if i else '',
            '2026-01-01 11:00', '2026-01-01 12:00'] for i, oid in enumerate(ids)])
    excel(folder / '老人信息.xlsx', ['用户编码', 'name', '年龄'],
          [[oid, '合成' + oid, 70 + i] for i, oid in enumerate(ids)])
    for oid in ids:
        for phase in ('开始', '结束'):
            stage = folder / '服务图片' / CATEGORY / oid / phase
            stage.mkdir(parents=True)
            Image.new('RGB', (32, 32), 'green').save(stage / 'sample.png')
    return folder


def browser_checks(url, folder, sheet, get):
    from playwright.sync_api import sync_playwright, expect
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel='msedge', headless=True)
        page = browser.new_page(viewport={'width': 1312, 'height': 901})
        page.set_default_timeout(6000)
        errors = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.on('dialog', lambda dialog: dialog.accept())
        page.goto(url)
        loc = page.locator
        expect(loc('.home-screen')).to_contain_text('队列已暂停')
        assert loc('#importOrders').bounding_box()['y'] < loc('#tasksBtn').bounding_box()['y']

        def upload(picker, path, *, extra=False):
            loc('#importOrders').click()
            if extra:
                loc('#supplementBatch').click()
            with page.expect_file_chooser() as chooser:
                loc(f'[data-picker="{picker}"]').click()
            chooser.value.set_files(str(path))
            endpoint = '/api/import?supplement=true' if extra else '/api/import'
            with page.expect_response(url + endpoint) as reply:
                loc('#importSubmit').click()
            response = reply.value
            assert response.ok, response.text()
            expect(loc('#orderImport')).not_to_be_visible()
            return response.json()

        assert upload('batchFolder', folder)['added'] == 2
        expect(loc('tr[data-id]')).to_have_count(4)
        assert upload('batchFolder', folder)['unchanged'] == 2
        result = upload('batchSheets', sheet)
        assert result['added'] == result['visible'] == 1 and result['order_ids'] == ['SYN-X']
        expect(loc('tr[data-id]')).to_have_count(5)
        expect(loc('#importReceipt')).to_contain_text('新增 1 笔')
        loc('[data-nav=home]').click()
        expect(loc('#homeStats a')).to_have_count(5)
        expect(loc('#statReviewed')).to_have_text('0')
        columns = loc('.home-bottom > *').evaluate_all('nodes => nodes.map(n => n.getBoundingClientRect().width)')
        assert len(columns) == 2 and abs(columns[0]-columns[1]) < 1, columns
        assert loc('#categoryGrid').evaluate("e => getComputedStyle(e).gridTemplateColumns.split(' ').length") == 3
        loc('#statReviewed').click()
        expect(loc('#fReview')).to_have_value('reviewed')
        expect(loc('tr[data-id]')).to_have_count(0)
        loc('[data-nav=home]').click()
        expect(loc('#statTotal')).to_have_text('5')
        expect(loc('.material-ring')).to_have_attribute('aria-label', '材料齐全 4 / 5 笔')
        expect(loc('.material-links b')).to_have_text(['1', '1', '1'])
        expect(loc('.material-summary')).to_have_text('1 笔待补 · 共缺 3 项')
        expect(loc('.material-ring strong')).to_have_text('80%')
        expect(loc('.home-bottom > .card #homeRecent .recent-list a')).to_have_count(5)
        expect(loc('.home-insight-stack #globalAnalysis')).to_contain_text('审核覆盖率')
        page.set_viewport_size({'width':500,'height':480})
        loc('.material-summary.pending').click()
        expect(loc('td.order-id')).to_have_text('SYN-X')
        assert loc('#tableWrap').evaluate("e => e.scrollWidth <= e.clientWidth")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        loc('#batchMode').click()
        loc('td.order-id').click()
        expect(loc('.rowCheck:checked')).to_have_count(1)
        loc('#batchCancel').click()
        loc('td.order-id').click()
        expect(loc('#photoEmpty')).to_have_text('暂无服务照片')
        expect(loc('#comparePhotos')).to_have_count(0)
        loc('.crumb a').click()
        expect(loc('.orders-screen h1')).to_have_text('待补材料订单')
        expect(loc('.material-filters')).to_have_count(0)
        expect(loc('td.order-id')).to_have_text('SYN-X')
        page.set_viewport_size({'width':1312,'height':901})
        loc('[data-nav=orders]').click()
        expect(loc('tr[data-id]')).to_have_count(5)
        page.set_viewport_size({'width':1800,'height':950})
        widths = loc('tr[data-id]').first.locator('td').evaluate_all(
            'cells => cells.map(c => c.getBoundingClientRect().width)')
        assert max(widths[1:]) - min(widths[1:]) <= 2, widths
        page.set_viewport_size({'width':1312,'height':901})
        loc('#importReceipt a').first.click()
        expect(loc('tr[data-id]')).to_have_count(1)
        expect(loc('td.order-id')).to_have_text('SYN-X')
        for group in ('profile', 'start', 'end'):
            loc('[data-nav=home]').click()
            loc(f'.material-links [href$="={group}"]').click()
            expect(loc('tr[data-id]')).to_have_count(1)
            expect(loc('td.order-id')).to_have_text('SYN-X')
        loc('[data-nav=home]').click()
        loc('.material-ring').click()
        expect(loc('tr[data-id]')).to_have_count(4)
        assert upload('batchSheets', sheet)['unchanged'] == 1
        expect(loc('tr[data-id]')).to_have_count(5)
        expect(loc('#importReceipt')).to_contain_text('重复 1 笔')
        assert len(list((folder.parent / 'datas/pending').glob('web-*'))) == 2
        bad = excel(folder.parent / '重复订单.xlsx', ['订单编号'], [['SYN-1'], ['SYN-1']])
        loc('#importOrders').click()
        loc('#batchSheets').set_input_files(str(bad))
        with page.expect_response(url + '/api/import') as reply:
            loc('#importSubmit').click()
        assert reply.value.status == 422
        expect(loc('#importMessage')).to_contain_text('第 3 行')
        expect(loc('#importMessage')).to_contain_text('第 2 行重复')
        loc('#importCancel').click()
        people = excel(folder.parent / '补档.xlsx', ['用户编码', '姓名', '年龄'],
                       [['U-X', '合成补档', 74], ['U-MISSING', '未匹配', 66]])
        result = upload('batchSheets', people, extra=True)
        assert result['profiles'] == result['unmatched_profiles'] == 1
        assert upload('batchSheets', people, extra=True)['unchanged'] == 1
        album = folder.parent / '服务照片'
        end = album / '助洁/SYN-X/结束'
        end.mkdir(parents=True)
        Image.new('RGB', (16,16), 'orange').save(end/'end.png')
        assert upload('batchFolder', album, extra=True)['photos'] == 1
        assert upload('batchFolder', album, extra=True)['duplicate_photos'] == 1
        loc('[data-nav=home]').click()
        expect(loc('.material-links b')).to_have_text(['0', '1', '0'])
        loc('[data-nav=orders]').click()
        loc('tr[data-id="SYN-X"] td.order-id').click()
        expect(loc('#app')).to_contain_text('合成补档')
        expect(loc('#app')).to_contain_text('74岁')
        expect(loc('#photoLarge')).to_be_visible()
        expect(loc('#photoPosition')).to_have_text('结束 1 / 1')
        expect(loc('#comparePhotos')).to_have_count(0)
        loc('#addOrderPhotos').click()
        start = folder.parent/'start.png'
        Image.new('RGB', (16,16), 'blue').save(start)
        loc('#startFiles').set_input_files(str(start))
        with page.expect_response(url + '/api/import?supplement=true') as reply:
            loc('#importSubmit').click()
        assert reply.value.json()['photos'] == 1
        expect(loc('#orderImport')).not_to_be_visible()
        assert all(len(v) == 1 for v in get('/api/orders/SYN-X')['images'].values())
        loc('[data-nav=home]').click()
        expect(loc('.material-ring')).to_have_attribute('aria-label', '材料齐全 5 / 5 笔')
        expect(loc('.material-summary')).to_have_text('全部齐全')
        expect(loc('.material-ring strong')).to_have_text('100%')
        loc('a.category-item').filter(has_text='助洁').first.click()
        expect(loc('#fCategory')).to_have_value('助洁')
        expect(loc('td.order-id')).to_have_text('SYN-X')
        loc('td.order-id').click()
        expect(loc('#photoPosition')).to_have_text('开始 1 / 1')
        loc('#nextPhoto').click()
        expect(loc('#photoPosition')).to_have_text('结束 1 / 1')
        expect(loc('#nextPhoto')).to_be_disabled()
        loc('#comparePhotos').click()
        expect(loc('#photoCompare')).to_be_visible()
        expect(loc('#photoCompare img')).to_have_count(2)
        page.wait_for_function("() => [...document.querySelectorAll('#photoCompare img')].every(i => i.naturalWidth)")
        page.keyboard.press('Escape')
        expect(loc('#photoCompare')).not_to_be_visible()
        loc('#prevPhoto').click()
        expect(loc('#prevPhoto')).to_be_disabled()
        loc('[data-nav=orders]').click()
        expect(loc('tr[data-id]')).to_have_count(5)
        expect(loc('.material-filters')).to_have_count(0)
        loc('thead #fCategory').select_option(label='助洁')
        expect(loc('tr[data-id]')).to_have_count(1)
        loc('#resetFilters').click()
        loc('thead #fSearch').fill('合成SYN-A')
        expect(loc('tr[data-id]')).to_have_count(1)
        loc('td.order-id').click()
        expect(loc('#app')).to_contain_text('合成SYN-A')
        for value in ('70岁', '合成路1号', '执行人编码', 'EMP001'):
            expect(loc('#app')).to_contain_text(value)
        assert get('/api/orders/SYN-B')['staff'] == '合成员工'
        loc('.crumb a').click()
        expect(loc('#fSearch')).to_have_value('合成SYN-A')
        expect(loc('td.order-id')).to_have_text('SYN-A')
        loc('[data-nav=orders]').click()
        loc('#resetFilters').click()
        expect(loc('.rowCheck')).to_have_count(0)
        loc('#batchMode').click()
        row = loc('tr[data-id="SYN-A"] td.order-id')
        row.click()
        expect(loc('.rowCheck:checked')).to_have_count(1)
        expect(loc('#batchAudit')).to_be_enabled()
        row.click()
        expect(loc('.rowCheck:checked')).to_have_count(0)
        row.click()
        loc('tr[data-id="SYN-B"] td.order-id').click()
        expect(loc('.rowCheck:checked')).to_have_count(2)
        assert page.url.endswith('#/orders')
        loc('#deleteConfirm').click()
        expect(loc('tr[data-id]')).to_have_count(3)
        loc('#batchCancel').click()
        loc('#recycleLink').click()
        expect(loc('[data-order-restore]')).to_have_count(2)
        for oid in ('SYN-A', 'SYN-B'):
            loc(f'[data-order-restore="{oid}"]').click()
            expect(loc(f'[data-order-restore="{oid}"]')).to_have_count(0)
        loc('#recycleLink').click()
        expect(loc('tr[data-id]')).to_have_count(5)
        assert not sum(get('/api/stats')['jobs'].values())
        loc('#batchMode').click()
        for oid in ('SYN-A', 'SYN-B'):
            loc(f'tr[data-id="{oid}"] td.order-id').click()
        with page.expect_response(url + '/api/audit/review-selected') as reply:
            loc('#batchAudit').click()
        assert reply.value.json()['queued'] == 2
        assert get('/api/stats')['queue_paused']
        assert not errors, errors
        browser.close()
        print('PASS folder, Excel, duplicate skip, filters, detail, batch selection, trash and restore')


def verify(root):
    data = root / 'datas'
    os.environ.update(AUDIT_DATA_ROOT=str(data), DEMO_DB=str(root / 'demo.sqlite3'),
                      DEMO_RUNS=str(root / 'runs'), DEMO_CONFIG=str(root / 'config.json'),
                      DEMO_ARCHIVE=str(root / 'none'), AUDIT_API_URL='http://127.0.0.1:1/v1/chat/completions',
                      AUDIT_EXECUTOR='direct', VLLM_API_KEY='synthetic-unused')
    (root / 'config.json').write_text('{"scan_seconds":1}', 'utf8')
    import app
    from audit import audit_core, store
    archive = package(data / 'processed/history', ['SYN-OLD'])
    folder = package(root / 'upload', ['SYN-A', 'SYN-B'])
    sheet = excel(root / '月度订单导出.xlsx', ['订单导出'], [['订单编号', '服务类别', '被服务人编码'], ['SYN-X', '助洁', 'U-X']])
    store.init()
    store.version_add('SYN-FAIL', source='manual', status='failed', fingerprint='old')
    with socket.socket() as sock, patch.object(audit_core, 'api_reachable') as probe, \
            patch.object(audit_core, 'call_api') as model:
        sock.bind(('127.0.0.1', 0))
        url = 'http://127.0.0.1:' + str(sock.getsockname()[1])
        server = uvicorn.Server(uvicorn.Config(app.app, log_level='warning'))
        thread = threading.Thread(target=server.run, kwargs={'sockets': [sock]}, daemon=True)
        thread.start()
        client = build_opener(ProxyHandler({}))

        def get(path):
            with client.open(url + path, timeout=5) as response:
                return json.load(response)

        try:
            deadline = time.monotonic() + 10
            while not server.started:
                assert thread.is_alive() and time.monotonic() < deadline
                time.sleep(.05)
            assert get('/api/system')['worker']['executor'] == 'direct'
            assert audit_core.load_config()['json_mode'] == 'audit.v7'
            assert get('/api/stats')['total'] == 1
            shutil.copytree(package(root / 'late', ['SYN-FAIL']), data / 'pending/late')
            # Stats reads the worker snapshot, never forcing a rescan via /api/orders.
            while get('/api/stats')['total'] != 2:
                assert time.monotonic() < deadline
                time.sleep(.1)
            with patch.object(app, 'material_key', side_effect=AssertionError('unexpected photo hashing')):
                assert app.stats()['total'] == 2
            assert get('/api/orders/SYN-OLD')['archived']
            assert all(app.current_orders()[oid]['local_only'] for oid in ('SYN-OLD', 'SYN-FAIL'))
            if '--browser' in sys.argv:
                browser_checks(url, folder, sheet, get)
            stats = get('/api/stats')
            assert not stats['auto_enabled'] and stats['queue_paused']
            jobs = get('/api/jobs')
            assert len(jobs) == (2 if '--browser' in sys.argv else 0)
            assert all(j['reason'] == 'manual' and j['state'] == 'queued' for j in jobs)
            assert stats['versions'] == 1
            assert archive.exists() and (data / 'pending/late').exists()
            shutil.copytree(archive, data / 'pending/resent')
            assert not get('/api/orders/SYN-OLD')['archived']
            assert app.current_orders()['SYN-OLD']['local_only']
            # A renamed workbook can contain a cover, order list and profiles.
            exported = data / 'pending' / '合成导出.xlsx'
            book = Workbook()
            book.active.append(['说明页'])
            orders = book.create_sheet('订单')
            orders.append(['清单'])
            orders.append([' 订单编号 ', '被服务人编码', '服务类别'])
            orders.append(['SYN-C', 'U3', '助洁'])
            elders = book.create_sheet('档案')
            elders.append(['用户编码', '姓名', '年龄'])
            elders.append(['U3', '合成丙', 73])
            book.save(exported)
            detail = get('/api/orders/SYN-C')
            assert detail['elder_name'] == '合成丙' and detail['elder_age'] == '73'
            previous = get('/api/stats')['intake']['revision']
            elders.cell(2, 2, '合成甲乙')
            book.save(exported)
            book.close()
            assert get('/api/orders/SYN-C')['elder_name'] == '合成甲乙'
            assert get('/api/stats')['intake']['revision'] != previous
            bad = data / 'pending' / 'bad' / '重复行.xlsx'
            excel(bad, ['订单号'], [['INVALID'], ['INVALID']])
            assert get('/api/orders/SYN-C')['elder_name'] == '合成甲乙'
            assert any('第 3 行' in n['reason'] for n in get('/api/stats')['intake']['notices'])
            assert not list((data / 'pending').glob('.upload-*'))
            assert not probe.called and not model.called
            print('PASS paused scan, manual-only history, zero automatic jobs, model calls or probes')
        finally:
            server.should_exit = True
            thread.join(10)
            assert not thread.is_alive()


if __name__ == '__main__':
    with TemporaryDirectory() as tmp:
        verify(Path(tmp))
