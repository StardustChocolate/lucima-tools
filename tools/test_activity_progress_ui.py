"""Activity tabs, live battle window and mobile layout with an offline API."""
from copy import deepcopy
from pathlib import Path
import unittest
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright


ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / "frontend/app.js").read_text(encoding="utf-8")


def battle_snapshot():
    return {"sceneId": "BH610_1_13", "wave": 0,
            "allies": [{"id": f"1-0-{i}", "name": f"我方角色{i}", "avatar": f"/assets/avatars/H{i + 1:03}.png",
                        "hpPercent": 100 if i else 0, "dead": i == 0} for i in range(4)],
            "enemies": [{"id": f"2-0-{i}", "name": f"敌方角色{i}", "avatar": "/assets/avatars/H009.png",
                         "hpPercent": 52.5 if i == 0 else 100, "dead": False} for i in range(6)]}


def function_source(name):
    start = SOURCE.index(f"function {name}(")
    return SOURCE[start:SOURCE.index("\n}", start) + 2]


class ActivityProgressUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def setUp(self):
        self.context = self.browser.new_context(viewport={"width": 390, "height": 844})
        self.context.route("**/*", lambda route: route.abort())
        self.context.route("**/assets/avatars/*", lambda route: route.fulfill(
            body=(ROOT / "assets/avatars" / Path(urlsplit(route.request.url).path).name).read_bytes(),
            content_type="image/png"))
        self.context.route("**/assets/potential/*", lambda route: route.fulfill(
            path=ROOT / "assets/potential" / Path(urlsplit(route.request.url).path).name,
            content_type="image/png"))
        self.page = self.context.new_page()
        self.page.set_default_timeout(3000)
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.page.set_content('<base href="https://activity-progress.invalid"><main id="widgets" style="padding:16px"></main>'
                              '<div class="message-toast-region" id="messageToastRegion"></div>')
        self.page.add_style_tag(path=str(ROOT / "frontend/style.css"))
        self.page.add_script_tag(path=str(ROOT / "frontend/reward-track.js"))
        self.page.add_script_tag(path=str(ROOT / "frontend/equipment-sale.js"))
        activity = SOURCE[SOURCE.index('const ACT_LS ='):SOURCE.index('const itemIcon =')]
        sweep = SOURCE[SOURCE.index('const SWEEP_LS ='):SOURCE.index('// ---------- 虚构深渊')]
        shared = "\n".join(function_source(name) for name in (
            "filterEscape", "heroPortraitHTML", "abyssBattleHTML",
            "renderStoryBattle", "bindAccountPanel", "accountPanelKey", "bindStandardAccountPanels",
            "applyStateSyncMeta"))
        main_story = "\n".join(function_source(name) for name in (
            "renderMainStoryWidget", "bindMainStoryWidget", "applyMainStoryProgress",
            "reloadMainStoryAfterStateSync", "showMessageToast"))
        self.page.add_script_tag(content="""
          let activeAccount = 'alpha';
          const $ = id => document.getElementById(id);
          const ACCOUNTS = {alpha: {stateRevision:1, stateSyncError:null}, beta: {stateRevision:1, stateSyncError:null}};
          const values = {}, calls = [], logs = [];
          const uiState = {};
          const accountUi = (email = activeAccount) => uiState[email] ||= {panels:{}, optionCache:{}};
          const accountPanelExpanded = key => accountUi().panels[key] === true;
          const setAccountPanelExpanded = (key, expanded) => { accountUi().panels[key] = !!expanded; };
          const accountOptionCache = (key, email) => accountUi(email).optionCache[key] ?? null;
          const setAccountOptionCache = (key, value, email) => { accountUi(email).optionCache[key] = value; };
          const frontendStorageGet = key => values[key];
          const frontendStorageSet = (key, value) => {values[key] = value;};
          const taskIconHTML = () => '';
          const GRADE_ICON = '/assets/potential/';
          const checkboxUIHTML = () => '';
          const log = (...args) => logs.push(args);
          const logTo = (...args) => logs.push(args);
          const logResult = (...args) => logs.push(args);
          const applyStatus = () => {};
          const refreshAccountStatus = () => {};
          const clampCount = value => Math.min(999, Math.max(1, Number(value) || 1));
          const TASKS = [{id:'activity_scene', name:'活动关卡', desc:'选择当期活动、队伍与助战好友，按次数扫荡或自动推进已开放关卡'}];
          const DATA = {scenes:[{id:'BH610_1_12', name:'困难'}],
            teams:[{id:'T', name:'我的队伍'},{id:'T2', name:'第二队'}],
            activities:[{id:'BH610',name:'活动测试',completed:2,total:13}]};
          const sweepTasks = [{id:'hunt_sweep', name:'讨伐扫荡', sweepKind:'hunt'},
            {id:'element_sweep', name:'元素探索', sweepKind:'elf'}];
          const sweepData = {elements:[{id:'fire',name:'火'},{id:'water',name:'水'}],
            scenes:[{id:'stage1', name:'关卡 1', element:'water'}], teams:structuredClone(DATA.teams)};
          let failSweepOptions = false, holdSweepOptions = false, finishSweepOptions;
          const itemIcon = id => '/assets/items/' + id + '.png';
          const REWARDS = {story:{tracks:[{id:'BranchH610',name:'活动测试',progress:1,tiers:[
            {target:1,label:'1-1',state:'ready',rewards:[{item:'2',count:50,name:'钻石'}]},
            {target:2,label:'完成',state:'progress',rewards:[]}]}]},achievement:{claimable:1,claimed:1,total:3,
              groups:[{name:'活动测试',tasks:[
                {label:'完成所有故事',target:1,state:'ready'},
                {label:'关卡完成次数',target:30,count:12,state:'progress'},
                {label:'困难难度通关',target:5,state:'claimed'}]}]}};
          let finishRun, finishOptions, holdOptions = false, failOptions = false;
          let finishRewards, holdRewards = false, failRewards = false;
          let finishSupports, holdSupports = false;
          let finishMainStory, finishMainStoryRewards;
          let finishMainStoryOptions, holdMainStoryOptions = false, failMainStoryOptions = false;
          let mainStoryData = {stage:{id:'1_6_4', name:'第 1 部 · 6-4', serverBattle:true},
            teams:DATA.teams, running:false, pending:false};
          const supportData = {supports:[{cuid:'51',name:'新助战',hero:{name:'队长',level:60,grade:'SS',avatar:'/assets/avatars/H009.png'}}],
            favorites:[{cuid:'42',name:'收藏好友甲',online:false,hero:{name:'队长',level:50,grade:'A',avatar:'/assets/avatars/H001.png'}}]};
          const api = async (url, body) => {
            const [path, query] = url.split('?');
            const email = new URLSearchParams(query).get('account') || activeAccount;
            calls.push({path:url, body, account: email});
            if (path === '/api/sweep/options') {
              if (failSweepOptions) throw new Error('offline');
              const snapshot = structuredClone(sweepData);
              if (holdSweepOptions) return new Promise(resolve => {finishSweepOptions = () => resolve(snapshot);});
              return snapshot;
            }
            if (path === '/api/activity/options') {
              if (failOptions) throw new Error('offline');
              if (holdOptions) return new Promise(resolve => {finishOptions = resolve;});
              return {...structuredClone(DATA), supportFavorites: structuredClone(supportData.favorites)};
            }
            if (path === '/api/activity/supports') {
              if (holdSupports) return new Promise((resolve, reject) => {finishSupports = {resolve, reject};});
              return structuredClone(supportData);
            }
            if (path === '/api/support/favorite') {
              return {ok:true, favorite:{...supportData.supports[0], online:true}};
            }
            if (path === '/api/activity/progress/run') return new Promise(resolve => {finishRun = resolve;});
            if (path === '/api/main-story/options') {
              if (failMainStoryOptions) throw new Error('offline');
              const data = {...structuredClone(mainStoryData), supportFavorites: structuredClone(supportData.favorites)};
              if (new URLSearchParams(query).get('replayIncomplete') === '1' && mainStoryData.stage.id === '1_6_4') {
                data.stage = {id:'1_1_2', name:'第 1 部 · 1-2', serverBattle:false, replay:true};
              }
              if (holdMainStoryOptions) return new Promise(resolve => {finishMainStoryOptions = () => resolve(data);});
              return data;
            }
            if (path === '/api/main-story/run') return new Promise(resolve => {finishMainStory = resolve;});
            if (path === '/api/main-story/cancel') return {ok:true, running:true};
            if (path === '/api/main-story/rewards') return new Promise(resolve => {finishMainStoryRewards = resolve;});
            if (path === '/api/activity/rewards/options') {
              if (failRewards) throw new Error('offline');
              if (holdRewards) return new Promise(resolve => {finishRewards = resolve;});
              return structuredClone(REWARDS);
            }
            if (path === '/api/activity/rewards/claim') {
              if (body.kind === 'achievement') REWARDS.achievement = {...REWARDS.achievement,claimable:0,claimed:2,
                groups:REWARDS.achievement.groups.map(g => ({...g,tasks:g.tasks.map(t =>
                  t.state === 'ready' ? {...t,state:'claimed'} : t)}))};
              if (body.kind === 'story') REWARDS.story = {...REWARDS.story, tracks:REWARDS.story.tracks.map(t =>
                ({...t, tiers:t.tiers.map(node => node.state === 'ready' ? {...node,state:'claimed'} : node)}))};
              return {ok:true, detail:'已领取 1 项奖励', rewards:structuredClone(REWARDS)};
            }
            return {ok:true};
          };
        """ + shared + sweep + activity + main_story + """
          function mount() {
            $('widgets').innerHTML = renderActivityWidget(TASKS[0]);
            bindActivityWidget('activity_scene');
            $('act-activity_scene').querySelector('.shop-body').classList.remove('hidden');
          }
          function mountMainStory() {
            $('main_story')?.remove();
            $('widgets').insertAdjacentHTML('beforeend', renderMainStoryWidget({id:'main_story',name:'主线关卡',desc:'自动推进主线关卡'}));
            bindStandardAccountPanels($('widgets'), 'manual');
            bindMainStoryWidget($('main_story'));
          }
          function mountSweep() {
            $('act-activity_scene')?.remove();
            for (const task of sweepTasks) {
              $(`sweep-${task.id}`)?.remove();
              $('widgets').insertAdjacentHTML('beforeend', renderSweepWidget({...task,desc:''}));
              bindSweepWidget(task.id);
            }
          }
          const waitRequestDelayBetweenIterations = async () => {};
          mount();
          loadActivityStages('activity_scene');
        """)

    def tearDown(self):
        self.context.close()

    def select_progress(self):
        self.page.click('[data-act-mode="progress"]')

    def test_sweeps_update_after_snapshot_sync_and_keep_valid_selections(self):
        self.page.evaluate('mountSweep()')
        hunt = self.page.locator('#sweep-hunt_sweep')
        element = self.page.locator('#sweep-element_sweep')
        for panel in (hunt, element):
            self.assertEqual(panel.locator('.act-options-refresh').count(), 0)
            panel.locator('.sweep-toggle').click()
            panel.locator('.sweep-element .dd-btn').click()
            panel.locator('.sweep-element [data-val="water"]').click()
        hunt.locator('.sweep-team .dd-btn').click()
        hunt.locator('.sweep-team [data-val="T2"]').click()
        element.locator('.sweep-toggle').click()

        self.page.evaluate("""() => {
            sweepData.scenes.unshift({id:'stage2', name:'关卡 2', element:'water'});
            applyStateSyncMeta('alpha', {stateRevision:2});
        }""")
        hunt.locator('.sweep-scene [data-val="stage2"]').wait_for(state='attached')
        self.assertEqual(hunt.locator('.sweep-scene .dd-cur').inner_text(), '关卡 1')
        self.assertEqual(hunt.locator('.sweep-team .dd-cur').inner_text(), '第二队')
        self.assertEqual(element.locator('.sweep-scene [data-val="stage2"]').count(), 0)
        element.locator('.sweep-toggle').click()
        element.locator('.sweep-scene [data-val="stage2"]').wait_for(state='attached')
        self.assertEqual(element.locator('.sweep-scene .dd-cur').inner_text(), '关卡 1')
        self.assertEqual(self.errors, [])

    def test_sweep_options_retry_keeps_the_scene_row_stable(self):
        self.page.set_viewport_size({'width': 320, 'height': 844})
        self.page.evaluate('failSweepOptions = true; mountSweep()')
        hunt = self.page.locator('#sweep-hunt_sweep')
        hunt.locator('.sweep-toggle').click()
        start = hunt.locator('.sweep-start')
        retry = hunt.get_by_role('button', name='加载失败 · 重试', exact=True)
        retry.wait_for()
        self.assertTrue(start.is_disabled())
        self.assertTrue(hunt.locator('.sweep-scene-slot').get_by_role('button', name='加载失败 · 重试').is_visible())
        self.page.evaluate('failSweepOptions = false; holdSweepOptions = true')
        retry.click()
        self.assertEqual(hunt.locator('.sweep-scene-slot .dd-loading').inner_text(), '加载中…')
        self.page.evaluate('finishSweepOptions(); holdSweepOptions = false')
        hunt.locator('.sweep-scene .dd-btn').wait_for()
        start_position = start.bounding_box()
        self.page.evaluate("failSweepOptions = true; applyStateSyncMeta('alpha', {stateRevision:2});")
        retry = hunt.get_by_role('button', name='更新失败 · 重试', exact=True)
        retry.wait_for()
        self.assertEqual(hunt.locator('.act-options-retry:visible').count(), 1)
        self.assertEqual(start.bounding_box(), start_position)
        self.assertTrue(start.is_enabled())
        self.assertFalse(self.page.evaluate('document.documentElement.scrollWidth > innerWidth'))
        self.page.evaluate('failSweepOptions = false; holdSweepOptions = true')
        retry.click()
        self.assertEqual(hunt.locator('.sweep-option-update').inner_text(), '加载中…')
        self.page.evaluate("""() => {
            sweepData.teams[0].name = '最新队伍';
            applyStateSyncMeta('alpha', {stateRevision:3});
            finishSweepOptions();
            holdSweepOptions = false;
        }""")
        hunt.get_by_text('最新队伍', exact=True).first.wait_for()
        self.assertTrue(retry.is_hidden())
        self.assertEqual(start.bounding_box(), start_position)
        self.assertEqual(self.errors, [])

    def test_sweep_counts_request_a_numeric_keyboard_and_keep_integer_limits(self):
        self.page.set_viewport_size({'width': 390, 'height': 844})
        for panel_id in ('act-activity_scene', 'sweep-hunt_sweep', 'sweep-element_sweep'):
            with self.subTest(panel=panel_id):
                if panel_id == 'sweep-hunt_sweep':
                    self.page.evaluate('mountSweep()')
                panel = self.page.locator(f'#{panel_id}')
                if panel_id != 'act-activity_scene':
                    panel.locator('.sweep-toggle').click()
                count = panel.get_by_role('spinbutton', name='扫荡次数')
                self.assertEqual(count.get_attribute('inputmode'), 'numeric')
                self.assertEqual(count.get_attribute('step'), '1')
                count.fill('1234')
                count.blur()
                self.assertEqual(count.input_value(), '123')
                count.fill('0')
                count.blur()
                self.assertEqual(count.input_value(), '1')
                panel.get_by_role('button', name='增加扫荡次数').click()
                self.assertEqual(count.input_value(), '2')
                count.fill('999')
                count.blur()
                panel.get_by_role('button', name='增加扫荡次数').click()
                self.assertEqual(count.input_value(), '999')
                if panel_id != 'act-activity_scene':
                    panel.locator('.sweep-toggle').click()
        self.assertEqual(self.errors, [])

    def publish_battle(self, battle=None, *, running=True):
        self.page.evaluate("snapshot => applyActivityProgress('alpha', snapshot)", {
            "running": running, "progress": {"completed": 12, "total": 13,
                "stageName": "精英关卡", "detail": "挑战中" if running else "挑战完成", "battle": battle}})

    def test_mode_switch_uses_common_styles_and_hides_sweep_only_controls(self):
        self.assertEqual(self.page.locator('.act-start').inner_text(), '▶ 开始扫荡')
        self.select_progress()
        self.assertTrue(self.page.locator('.act-family-slot').is_visible())
        self.assertFalse(self.page.locator('.act-scene-slot').is_visible())
        self.assertFalse(self.page.locator('.act-count').is_visible())
        self.assertFalse(self.page.locator('.act-quick-row').is_visible())
        self.assertFalse(self.page.locator('.act-urgent-control').is_visible())
        self.assertEqual(self.page.locator('.act-start').inner_text(), '▶ 开始推关')
        self.page.click('[data-act-mode="sweep"]')
        self.assertTrue(self.page.locator('.act-count').is_visible())
        self.assertTrue(self.page.locator('.act-scene-slot').is_visible())
        self.assertEqual(self.errors, [])

    def test_run_cancel_progress_and_completion_stay_scoped_to_the_originating_account(self):
        self.select_progress()
        self.page.click('.act-start')
        call = self.page.evaluate('calls.at(-1)')
        self.assertEqual(call['path'], '/api/activity/progress/run')
        self.assertEqual(call['body'], {'account': 'alpha', 'family': 'BH610', 'teamId': 'T', 'supportCuid': None})
        self.page.evaluate("applyActivityProgress('alpha', {running:true,progress:{completed:3,total:13,stageName:'关卡4',detail:'挑战中',battle:{wave:2}}})")
        self.assertIn('第 3 波', self.page.locator('.act-progress-status').inner_text())
        self.assertTrue(self.page.locator('.act-battle-progress').is_visible())
        self.page.evaluate("activeAccount = 'beta'; mount();")
        self.assertEqual(self.page.locator('.act-start').inner_text(), '▶ 开始扫荡')
        self.page.evaluate("activeAccount = 'alpha'; mount();")
        self.assertEqual(self.page.locator('.act-start').inner_text(), '停止推关')
        self.page.click('.act-start')
        self.assertEqual(self.page.evaluate('calls.at(-1).body.account'), 'alpha')
        self.assertEqual(self.page.evaluate('calls.at(-1).path'), '/api/activity/progress/cancel')
        self.assertEqual(self.page.locator('.act-start').inner_text(), '停止中…')
        self.page.evaluate("finishRun({ok:false,detail:'自动推关已停止',activityProgress:{running:false,progress:{completed:3,total:13,detail:'自动推关已停止'}}})")
        self.page.wait_for_function("!actProgressRunning.alpha")
        self.assertIn('已停止', self.page.locator('.act-progress-status').inner_text())
        self.assertEqual(self.page.locator('.act-start').inner_text(), '▶ 开始推关')
        self.assertFalse(self.page.locator('.act-battle-progress').is_visible())
        self.assertEqual(self.errors, [])

    def test_returning_to_an_open_running_panel_uses_its_account_cache_without_new_work(self):
        self.page.wait_for_function("document.querySelector('.act-family .dd-cur')")
        # The fixture starts with the body visible. Close then reopen it through
        # the real control so alpha records its expanded panel state.
        self.page.click('.act-toggle')
        self.page.click('.act-toggle')
        self.select_progress()
        self.page.click('.act-start')
        self.assertEqual(self.page.evaluate('calls.at(-1).path'), '/api/activity/progress/run')
        option_calls = self.page.evaluate("calls.filter(call => call.path === '/api/activity/options').length")
        progress_calls = self.page.evaluate("calls.filter(call => call.path === '/api/activity/progress/run').length")

        self.page.evaluate("activeAccount = 'beta'; mount(); activeAccount = 'alpha'; mount();")
        self.page.wait_for_timeout(30)

        self.assertEqual(self.page.evaluate("calls.filter(call => call.path === '/api/activity/options').length"), option_calls)
        self.assertEqual(self.page.evaluate("calls.filter(call => call.path === '/api/activity/progress/run').length"), progress_calls)
        self.assertEqual(self.page.locator('.act-start').inner_text(), '停止推关')
        self.page.evaluate("finishRun({ok:false,detail:'已停止',activityProgress:{running:false,progress:{completed:0,total:13,detail:'已停止'}}})")
        self.page.wait_for_function("!actProgressRunning.alpha")
        self.assertEqual(self.errors, [])

    def test_battle_window_updates_health_and_waves_and_restores_only_its_account(self):
        self.select_progress()
        self.publish_battle()
        panel = self.page.locator('.act-battle-progress')
        self.assertFalse(panel.is_visible())
        battle = battle_snapshot()
        self.publish_battle(battle)
        self.assertTrue(panel.is_visible())
        self.assertEqual(panel.locator('.abyss-battle-scene').inner_text(), '精英关卡')
        self.assertEqual(panel.locator('.abyss-battle-wave').inner_text(), '第 1 波')
        self.assertEqual(panel.locator('.enemies .abyss-battle-member').count(), 6)
        self.assertEqual(panel.locator('.allies .abyss-battle-member').count(), 4)
        self.assertEqual(panel.locator('.enemies [role=progressbar]').first.get_attribute('aria-valuenow'), '52.5')
        self.assertIn('dead', panel.locator('.allies .abyss-battle-member').first.get_attribute('class'))
        self.page.evaluate("window.firstEnemy = document.querySelector('.act-battle-progress .enemies .abyss-battle-member')")
        self.publish_battle(deepcopy(battle))
        self.assertTrue(self.page.evaluate("firstEnemy === document.querySelector('.act-battle-progress .enemies .abyss-battle-member')"))
        battle.update(wave=2, enemies=[{**battle['enemies'][0], 'id': '2-2-0', 'hpPercent': 20}])
        self.publish_battle(battle)
        self.assertEqual(panel.locator('.abyss-battle-wave').inner_text(), '第 3 波')
        self.assertEqual(panel.locator('.enemies .abyss-hp-percent').inner_text(), '20%')
        self.page.evaluate("activeAccount = 'beta'; mount()")
        self.assertFalse(panel.is_visible())
        self.publish_battle(battle)
        self.assertFalse(panel.is_visible())
        self.page.evaluate("activeAccount = 'alpha'; mount()")
        self.assertTrue(panel.is_visible())
        self.assertEqual(panel.locator('.abyss-battle-wave').inner_text(), '第 3 波')
        self.publish_battle()
        self.assertFalse(panel.is_visible(), 'Returning to a non-WebSocket stage clears the battle window')
        self.assertEqual(panel.locator('.abyss-battle-member').count(), 0)
        self.publish_battle(battle)
        self.publish_battle(battle, running=False)
        self.assertFalse(panel.is_visible(), 'Ending the run hides even a stale final battle snapshot')
        self.assertEqual(self.errors, [])

    def test_live_battle_window_fits_mobile_and_desktop_in_both_themes(self):
        self.select_progress()
        self.publish_battle(battle_snapshot())
        panel = self.page.locator('.act-battle-progress')
        for theme in ('dark', 'light'):
            for width in (360, 390, 1280):
                with self.subTest(theme=theme, width=width):
                    self.page.set_viewport_size({'width': width, 'height': 950})
                    self.page.evaluate("theme => document.documentElement.dataset.theme = theme", theme)
                    self.assertTrue(panel.is_visible())
                    self.assertFalse(self.page.evaluate('document.documentElement.scrollWidth > innerWidth'))
                    self.assertTrue(panel.evaluate("e => Array.from(e.querySelectorAll('.abyss-battle-member')).every(card => { const r=card.getBoundingClientRect(), p=e.getBoundingClientRect(); return r.left >= p.left && r.right <= p.right; })"))
        self.page.set_viewport_size({'width': 390, 'height': 950})
        self.page.evaluate("document.documentElement.dataset.theme = 'dark'")
        panel.screenshot(path=str(ROOT / 'previews/activity-battle-mobile.png'))
        self.assertEqual(self.errors, [])

    def test_mobile_light_dark_layout_and_persisted_mode(self):
        self.select_progress()
        for theme in ('dark', 'light'):
            for width in (360, 390, 1280):
                self.page.set_viewport_size({'width': width, 'height': 950})
                self.page.evaluate("theme => document.documentElement.dataset.theme = theme", theme)
                self.page.evaluate('mount()')
                self.assertTrue(self.page.locator('.act-family-slot').is_visible())
                self.assertFalse(self.page.locator('.act-count').is_visible())
                self.assertFalse(self.page.evaluate('document.documentElement.scrollWidth > innerWidth'))
        self.page.set_viewport_size({'width': 390, 'height': 950})
        self.page.evaluate("() => { mount(); return loadActivityStages('activity_scene'); }")
        self.page.screenshot(path=str(ROOT / 'previews/activity-progress-mobile.png'), full_page=True)
        self.assertEqual(self.errors, [])

    def test_options_from_previous_account_cannot_overwrite_current_config(self):
        self.page.evaluate("() => { holdOptions=true; void loadActivityStages('activity_scene',true); }")
        self.page.evaluate("activeAccount='beta'; mount(); finishOptions(DATA)")
        self.page.wait_for_timeout(30)
        self.assertEqual(self.page.evaluate('getActCfg().family'), '')
        self.assertEqual(self.page.evaluate('getActCfg().teamId'), '')
        self.assertEqual(self.errors, [])

    def test_first_activity_options_failure_has_one_retry_in_current_tab(self):
        self.page.evaluate("""() => {
            activeAccount = 'beta'; failOptions = true; mount();
            return loadActivityStages('activity_scene');
        }""")
        retry = self.page.locator('.settings-row .act-options-retry:visible')
        self.assertEqual(retry.count(), 1)
        self.assertEqual(retry.get_attribute('aria-label'), '加载失败 · 重试')
        self.assertTrue(self.page.locator('.act-scene-slot .act-options-retry').is_visible())
        self.select_progress()
        self.assertEqual(retry.count(), 1)
        self.assertTrue(self.page.locator('.act-family-slot .act-options-retry').is_visible())
        self.assertTrue(self.page.locator('.act-start').is_disabled())
        self.page.evaluate("failOptions = false; holdOptions = true")
        retry.click()
        self.assertEqual(self.page.locator('.act-family-slot .dd-loading').inner_text(), '加载中…')
        self.page.evaluate("finishOptions(DATA)")
        self.assertTrue(self.page.locator('.act-family .dd-cur').is_visible())
        self.assertEqual(retry.count(), 0)
        self.assertTrue(self.page.locator('.act-start').is_enabled())
        self.assertEqual(self.errors, [])

    def test_snapshot_refresh_failure_keeps_dropdowns_and_action_positions(self):
        for width in (320, 390, 900):
            with self.subTest(width=width):
                self.page.set_viewport_size({'width': width, 'height': 844})
                start = self.page.locator('.act-start')
                scene = self.page.locator('.act-scene .dd-btn')
                layout_before = (scene.bounding_box(), start.bounding_box())
                self.page.evaluate("""() => {
                    failOptions = true;
                    applyStateSyncMeta('alpha', {stateRevision: ACCOUNTS.alpha.stateRevision + 1});
                }""")
                retry = self.page.get_by_role('button', name='更新失败 · 重试')
                retry.wait_for()
                self.assertEqual(retry.count(), 1)
                self.assertEqual(scene.inner_text().splitlines()[0], '困难')
                self.assertEqual((scene.bounding_box(), start.bounding_box()), layout_before)
                self.assertTrue(start.is_enabled())
                self.assertFalse(self.page.evaluate('document.documentElement.scrollWidth > innerWidth'))
                self.page.evaluate("failOptions = false; holdOptions = true")
                retry.click()
                self.assertEqual(self.page.locator('.act-sweep-only .act-option-update').inner_text(), '加载中…')
                self.assertEqual((scene.bounding_box(), start.bounding_box()), layout_before)
                self.page.evaluate("holdOptions = false; finishOptions(DATA)")
                self.page.wait_for_function("!document.querySelector('.activity-story-widget').dataset.loading")
                self.assertEqual(retry.count(), 0)
        self.assertEqual(self.errors, [])

    def test_push_completion_refreshes_progress_and_new_sweep_choices(self):
        self.select_progress()
        self.assertEqual(self.page.locator('.act-options-refresh').count(), 0)
        self.page.locator('.act-team .dd-btn').click()
        self.page.get_by_text('第二队', exact=True).click()
        self.page.locator('.act-start').click()
        self.page.evaluate("""() => {
            DATA.activities[0].completed = 3;
            DATA.scenes.unshift({id:'BH610_1_13', name:'刚解锁的关卡'});
            finishRun({ok:true, detail:'挑战完成', activityProgress:{running:false}});
        }""")
        self.page.get_by_text('活动测试 · 已通关 3/13', exact=True).first.wait_for()
        self.assertEqual(self.page.locator('.act-team .dd-cur').inner_text(), '第二队')
        self.page.click('[data-act-mode="sweep"]')
        self.assertEqual(self.page.locator('.act-scene .dd-cur').inner_text(), '困难')
        self.page.locator('.act-scene .dd-btn').click()
        self.assertTrue(self.page.get_by_text('刚解锁的关卡', exact=True).is_visible())
        self.assertEqual(self.page.evaluate("calls.filter(c => c.path === '/api/activity/options').length"), 2)
        self.assertEqual(self.errors, [])

    def test_snapshot_sync_reads_activity_options_when_collapsed_panel_reopens(self):
        self.page.click('.act-toggle')
        option_calls = "calls.filter(c => c.path === '/api/activity/options').length"
        self.page.evaluate("""() => {
            DATA.scenes.push({id:'BH610_1_13', name:'刚解锁的关卡'});
            applyStateSyncMeta('alpha', {stateRevision:2});
        }""")
        self.assertEqual(self.page.evaluate(option_calls), 1)
        self.page.click('.act-toggle')
        self.page.locator('.act-scene .dd-btn').click()
        self.assertTrue(self.page.get_by_text('刚解锁的关卡', exact=True).is_visible())
        self.page.evaluate("applyStateSyncMeta('alpha', {stateRevision:1})")
        self.assertEqual(self.page.evaluate(option_calls), 2)
        self.assertEqual(self.errors, [])

    def test_slow_or_failed_supports_leave_local_options_usable(self):
        self.page.evaluate("""() => {
          activeAccount='beta'; mount(); holdSupports=true;
        }""")
        self.page.click('.act-toggle')
        self.page.click('.act-toggle')
        self.assertIn('困难', self.page.locator('.act-scene .dd-cur').inner_text())
        self.page.click('.act-team .dd-cur')
        self.page.get_by_text('第二队', exact=True).click()
        self.assertTrue(self.page.locator('.act-start').is_enabled())
        self.assertTrue(self.page.locator('.support-open-spinner').is_visible())
        self.assertEqual(self.page.evaluate("calls.filter(c => c.path.startsWith('/api/activity/supports')).length"), 1)
        self.page.click('.support-open')
        self.assertIn('正在加载', self.page.locator('.support-status').inner_text())
        self.page.evaluate("finishSupports.reject(new Error('offline'))")
        self.page.wait_for_selector('.support-status .act-options-retry')
        self.page.mouse.click(2, 2)
        self.select_progress()
        self.assertIn('活动测试', self.page.locator('.act-family .dd-cur').inner_text())
        self.assertEqual(self.page.evaluate("getActCfg().teamId"), 'T2')
        self.assertTrue(self.page.locator('.act-start').is_enabled())

    def test_saved_support_is_preserved_on_error_and_retry_only_reloads_supports(self):
        self.page.evaluate("""() => {
          activeAccount='beta'; setActCfg({supportCuid:'42'}); mount(); holdSupports=true;
          void loadActivityStages('activity_scene');
        }""")
        self.page.wait_for_selector('.act-team .dd-cur')
        self.assertTrue(self.page.locator('.act-start').is_enabled())
        self.page.click('.support-open')
        self.page.evaluate("finishSupports.reject(new Error('offline'))")
        self.assertEqual(self.page.evaluate("getActCfg().supportCuid"), '42')
        self.page.click('.support-status .act-options-retry')
        self.page.evaluate("finishSupports.resolve({supports:[{cuid:'42',name:'好友',hero:{}}], favorites:[]})")
        self.page.wait_for_selector('.sup-card.sel[data-cuid="42"]')
        self.page.get_by_role('button', name='确认', exact=True).click()
        self.assertEqual(self.page.locator('.support-current .sup-nm').inner_text(), '好友')
        self.assertTrue(self.page.locator('.act-start').is_enabled())
        self.assertEqual(self.page.evaluate("calls.filter(c => c.account==='beta').map(c=>c.path)"),
                         ['/api/activity/options', '/api/activity/supports?account=beta', '/api/activity/supports?account=beta'])
        self.assertEqual(self.errors, [])

    def test_activity_sweep_and_progress_use_saved_support_during_shared_preload(self):
        self.page.evaluate("""holdSupports = true;
          setActCfg({supportCuid:'42', count:1, urgentEnabled:false});
          mount(); mountMainStory();
        """)
        self.page.locator('#main_story .shop-toggle').click()
        self.page.locator('#act-activity_scene .act-toggle').click()
        self.select_progress()
        activity = self.page.locator('#act-activity_scene')
        start = activity.locator('.act-start')
        trigger = activity.locator('.support-open')
        self.assertTrue(trigger.locator('.support-open-spinner').is_visible())
        self.assertEqual(activity.locator('.support-current .hero-lv').inner_text(), '50')
        self.page.click('[data-act-mode="sweep"]')
        start.click()
        self.assertEqual(self.page.evaluate("calls.find(c => c.path === '/api/activity/run').body.supportCuid"), '42')
        self.select_progress()
        start.click()
        self.assertEqual(self.page.evaluate("calls.find(c => c.path === '/api/activity/progress/run').body.supportCuid"), '42')
        self.assertEqual(self.page.evaluate("calls.filter(c => c.path.startsWith('/api/activity/supports')).length"), 1)
        self.page.evaluate("supportData.favorites[0].hero.level = 55; finishSupports.resolve(supportData)")
        self.page.wait_for_function("document.querySelector('#act-activity_scene .support-current .hero-lv').textContent === '55'")
        self.assertEqual(trigger.inner_text(), '选择')
        self.page.evaluate("finishRun({ok:true})")
        self.assertEqual(self.errors, [])

    def test_activity_clears_uncached_support_and_pins_it_after_preload(self):
        self.page.evaluate("holdSupports = true; setActCfg({supportCuid:'51'}); mount()")
        self.select_progress()
        self.assertEqual(self.page.locator('.support-current').inner_text(), '未选择')
        self.assertTrue(self.page.locator('.act-start').is_enabled())
        self.page.evaluate("finishSupports.resolve({...supportData, supports:[{...supportData.supports[0], cuid:'99'}, ...supportData.supports]})")
        self.page.click('.support-open')
        self.assertEqual(self.page.locator('.support-list section').last.locator('.sup-card').first.get_attribute('data-cuid'), '51')
        self.assertEqual(self.page.locator('.sup-card.sel').count(), 0)
        self.assertEqual(self.errors, [])

    def test_main_story_runs_the_chosen_team_and_refreshes_after_settlement(self):
        self.page.evaluate("values['ark_main_story_support::alpha'] = JSON.stringify({cuid:'42'}); mountMainStory()")
        story = self.page.locator('#main_story')
        story.locator('.shop-toggle').click()
        button = story.locator('.main-story-start')
        sale = story.get_by_role('switch', name='装备自动分解')
        self.assertFalse(sale.is_checked())
        self.page.wait_for_function("!document.querySelector('.main-story-start').disabled")
        self.assertEqual(story.locator('.main-story-stage').inner_text(), '第 1 部 · 1-2 · 补三星')
        side = story.get_by_role('switch', name='清理支线关卡')
        self.assertTrue(side.is_checked())
        replay = story.get_by_role('switch', name='清理未三星关卡')
        self.assertTrue(replay.is_checked())
        self.assertTrue(self.page.evaluate("calls.some(c => c.path.startsWith('/api/main-story/options?') && c.path.includes('includeSide=1') && c.path.includes('replayIncomplete=1'))"))
        for width in (360, 1280):
            self.page.set_viewport_size({'width': width, 'height': 844})
            self.assertTrue(story.evaluate("""root => {
              const right = root.querySelector('.main-story-start').getBoundingClientRect().right;
              return Array.from(root.querySelectorAll('.settings-row > .target-score-toggle')).every(
                toggle => Math.abs(toggle.getBoundingClientRect().right - right) < 1);
            }"""))
        self.page.evaluate("""values['ark_equipment_sale::alpha'] = JSON.stringify({
            tiersByLevel: [[], [], [], [], [], [3], []], enhance: [0], reserveChips: false});""")
        sale.locator('xpath=..').click()
        story.locator('.main-story-picker .dd-btn').click()
        story.locator('.main-story-picker [data-val="T2"].dd-opt').click()
        button.click()
        self.assertEqual(button.inner_text(), '启动中…')
        self.page.evaluate("""battle => applyMainStoryProgress('alpha', true, battle,
            {id:'1_6_4', name:'第 1 部 · 6-4', serverBattle:true, replay:false})""", battle_snapshot())
        self.assertEqual(story.locator('.main-story-stage').inner_text(), '第 1 部 · 6-4')
        self.assertTrue(story.locator('.main-story-battle').is_visible())
        self.assertEqual(button.inner_text(), '停止')
        self.assertTrue(story.locator('.support-open').is_disabled())
        self.assertTrue(sale.is_disabled())
        self.assertTrue(replay.is_disabled())
        self.assertEqual(self.page.evaluate("calls.find(c => c.path === '/api/main-story/run').body"),
                         {'account': 'alpha', 'teamId': 'T2', 'supportCuid': '42', 'includeSide': True, 'replayIncomplete': True,
                          'saleRule': {'tiersByLevel': [[], [], [], [], [], [3], []],
                                       'enhance': [0], 'reserveChips': False}})
        button.click()
        self.assertTrue(side.is_disabled())
        self.assertEqual(self.page.evaluate("calls.find(c => c.path === '/api/main-story/cancel').body"), {'account': 'alpha'})
        self.page.evaluate("""mainStoryData.stage = {id:'1_6_6', name:'第 1 部 · 6-6', serverBattle:false};
            finishMainStory({ok:false, detail:'自动推关已停止'});""")
        self.page.wait_for_function("document.querySelector('.main-story-stage').textContent.endsWith('6-6')")
        self.assertFalse(button.is_disabled())
        self.assertEqual(self.page.locator('.message-toast.warn .message-toast-text').inner_text(), '自动推关已停止')
        self.assertFalse(story.locator('.main-story-battle').is_visible())
        story.locator('.main-story-side-toggle').click()
        self.page.wait_for_function("!document.querySelector('.main-story-replay').disabled")
        replay.locator('xpath=..').click()
        self.page.wait_for_function("!document.querySelector('.main-story-replay').disabled")
        self.page.evaluate("mountMainStory()")
        self.assertTrue(sale.is_checked())
        self.assertFalse(side.is_checked())
        self.assertFalse(replay.is_checked())
        self.page.evaluate("activeAccount = 'beta'; mountMainStory()")
        self.assertFalse(story.locator('.auto-equipment-sale').is_checked())
        self.assertTrue(story.locator('.main-story-side').is_checked())
        self.assertTrue(story.locator('.main-story-replay').is_checked())
        self.assertEqual(self.errors, [])

    def test_main_story_first_options_failure_retries_in_the_current_stage_row(self):
        self.page.evaluate("failMainStoryOptions = true; holdSupports = true; mountMainStory()")
        story = self.page.locator('#main_story')
        story.locator('.shop-toggle').click()
        retry = story.get_by_role('button', name='加载失败 · 重试', exact=True)
        retry.wait_for()
        self.assertTrue(retry.locator('xpath=..').locator('.main-story-stage').count())
        start = story.locator('.main-story-start')
        self.assertTrue(start.is_disabled())
        self.assertTrue(story.locator('.main-story-rewards').is_enabled())
        self.page.evaluate('failMainStoryOptions = false; holdMainStoryOptions = true;')
        retry.click()
        self.assertTrue(story.get_by_text('检测中…', exact=True).is_visible())
        self.assertTrue(start.is_disabled())
        self.page.evaluate('finishMainStoryOptions()')
        self.page.wait_for_function("!document.querySelector('.main-story-start').disabled")
        self.assertEqual(story.locator('.main-story-stage').inner_text(), '第 1 部 · 1-2 · 补三星')
        self.assertTrue(retry.is_hidden())
        self.assertEqual(self.page.evaluate("calls.filter(c => c.path.startsWith('/api/activity/supports')).length"), 1)
        self.assertEqual(self.errors, [])

    def test_main_story_preserves_stage_and_team_until_after_snapshot_update(self):
        self.page.set_viewport_size({'width': 320, 'height': 844})
        self.page.evaluate('mountMainStory()')
        story = self.page.locator('#main_story')
        story.locator('.shop-toggle').click()
        start = story.locator('.main-story-start')
        team = story.locator('.main-story-picker .dd-btn')
        team.click()
        story.get_by_text('第二队', exact=True).click()
        start_position = start.bounding_box()
        self.page.evaluate('failMainStoryOptions = true')
        story.get_by_role('switch', name='清理未三星关卡').locator('xpath=..').click()
        retry = story.get_by_role('button', name='更新失败 · 重试', exact=True)
        retry.wait_for()
        stage = story.locator('.main-story-stage')
        self.assertEqual(stage.inner_text(), '第 1 部 · 1-2 · 补三星')
        self.assertIn('第二队', team.inner_text())
        self.assertTrue(start.is_disabled())
        self.assertEqual(start.bounding_box(), start_position)
        self.assertFalse(self.page.evaluate('document.documentElement.scrollWidth > innerWidth'))

        self.page.evaluate('failMainStoryOptions = false; holdMainStoryOptions = true;')
        retry.click()
        self.assertTrue(story.get_by_text('检测中…', exact=True).is_visible())
        self.page.evaluate("""() => {
            mainStoryData.stage = {id:'1_6_6', name:'第 1 部 · 6-6'};
            applyStateSyncMeta('alpha', {stateRevision:2});
            finishMainStoryOptions();
        }""")
        self.page.wait_for_function("calls.filter(c => c.path.startsWith('/api/main-story/options?')).length === 4")
        self.assertEqual(stage.inner_text(), '第 1 部 · 1-2 · 补三星')
        self.assertTrue(start.is_disabled())
        self.page.evaluate('finishMainStoryOptions()')
        self.page.wait_for_function("!document.querySelector('.main-story-start').disabled")
        self.assertEqual(stage.inner_text(), '第 1 部 · 6-6')
        self.assertIn('第二队', team.inner_text())
        self.assertEqual(start.bounding_box(), start_position)
        self.assertTrue(retry.is_hidden())
        story.locator('.shop-toggle').click()
        self.page.evaluate("""holdMainStoryOptions = false;
            mainStoryData.stage = {id:'1_6_7', name:'第 1 部 · 6-7'};
            applyStateSyncMeta('alpha', {stateRevision:3});""")
        self.assertEqual(self.page.evaluate("calls.filter(c => c.path.startsWith('/api/main-story/options?')).length"), 4)
        story.locator('.shop-toggle').click()
        story.get_by_text('第 1 部 · 6-7', exact=True).wait_for()
        self.assertEqual(self.errors, [])

    def test_main_story_rewards_lock_start_until_claim_finishes(self):
        self.page.evaluate("mountMainStory()")
        story = self.page.locator('#main_story')
        story.locator('.shop-toggle').click()
        start = story.locator('.main-story-start')
        rewards = story.locator('.main-story-rewards')
        self.page.wait_for_function("!document.querySelector('.main-story-start').disabled")
        start_position = start.bounding_box()
        rewards.click()
        self.assertEqual(rewards.inner_text(), '领取中…')
        self.assertTrue(rewards.is_disabled())
        self.assertTrue(start.is_disabled())
        self.assertEqual(self.page.evaluate("calls.find(c => c.path === '/api/main-story/rewards').body"),
                         {'account': 'alpha'})
        self.page.evaluate("finishMainStoryRewards({ok:true, detail:'已领取 3 项主线奖励'})")
        self.page.wait_for_function("!document.querySelector('.main-story-start').disabled")
        self.assertFalse(rewards.is_disabled())
        self.assertEqual(self.page.locator('.message-toast.ok .message-toast-text').inner_text(), '已领取 3 项主线奖励')
        self.assertEqual(start.bounding_box(), start_position)
        self.assertEqual(story.locator('.main-story-status').count(), 0)
        rewards.click()
        self.page.evaluate("finishMainStoryRewards({ok:true, skipped:true, detail:'暂无可领取的主线奖励'})")
        info = self.page.locator('.message-toast.info')
        self.assertEqual(info.locator('.message-toast-text').inner_text(), '暂无可领取的主线奖励')
        self.assertEqual(info.locator('.message-toast-icon use').get_attribute('href'), '#ui-circle-info')
        self.assertEqual(start.bounding_box(), start_position)
        self.assertEqual(self.errors, [])

    def test_main_story_battle_tracks_waves_and_health_only_for_its_account(self):
        self.page.evaluate("mountMainStory()")
        self.page.locator('#main_story .shop-toggle').click()
        panel = self.page.locator('.main-story-battle')
        publish = "battle => applyMainStoryProgress('alpha', true, battle)"
        self.page.evaluate(publish, None)
        self.assertFalse(panel.is_visible())

        battle = {**battle_snapshot(), "sceneId": "1_6_4", "stageName": "第 1 部 · 6-4"}
        self.page.evaluate(publish, battle)
        self.assertTrue(panel.is_visible())
        self.assertEqual(panel.locator('.abyss-battle-scene').inner_text(), '第 1 部 · 6-4')
        self.assertEqual(panel.locator('.abyss-battle-wave').inner_text(), '第 1 波')
        self.assertEqual(panel.locator('.enemies [role=progressbar]').first.get_attribute('aria-valuenow'), '52.5')
        self.assertEqual(panel.locator('.allies .abyss-battle-member.dead').count(), 1)
        self.page.evaluate("window.firstStoryEnemy = document.querySelector('.main-story-battle .enemies .abyss-battle-member')")
        self.page.evaluate(publish, battle)
        self.assertTrue(self.page.evaluate("firstStoryEnemy === document.querySelector('.main-story-battle .enemies .abyss-battle-member')"))

        self.page.evaluate("activeAccount = 'beta'; setAccountPanelExpanded('manual:main_story', true); mountMainStory()")
        battle["wave"] = 1
        battle["enemies"][0]["hpPercent"] = 20
        self.page.evaluate(publish, battle)
        self.assertFalse(panel.is_visible())
        self.page.evaluate("mainStoryData.running = true; activeAccount = 'alpha'; mountMainStory()")
        self.assertTrue(panel.is_visible())
        self.assertEqual(panel.locator('.abyss-battle-wave').inner_text(), '第 2 波')
        self.assertEqual(panel.locator('.enemies .abyss-hp-percent').first.inner_text(), '20%')

        self.page.evaluate(publish, None)
        self.assertFalse(panel.is_visible())
        self.assertEqual(panel.locator('.abyss-battle-member').count(), 0)
        self.assertEqual(self.errors, [])

    def test_main_story_preloads_support_and_keeps_its_own_selection(self):
        self.page.evaluate("mountMainStory()")
        story = self.page.locator('#main_story')
        query_count = "calls.filter(c => c.path.startsWith('/api/activity/supports')).length"
        self.assertEqual(self.page.evaluate(query_count), 0)
        story.locator('.shop-toggle').click()
        self.page.wait_for_function("accountOptionCache('battleSupports')?.supports.length === 1")
        self.assertEqual(self.page.evaluate(query_count), 1)
        support_row = story.locator('.settings-row').filter(has=self.page.locator('.support-selection'))
        row_height = "row => row.getBoundingClientRect().height"
        empty_heights = {}
        for width in (320, 900):
            self.page.set_viewport_size({"width": width, "height": 700})
            empty_heights[width] = support_row.evaluate(row_height)
        story.locator('.support-open').click()
        dialog = story.get_by_role('dialog')
        self.assertTrue(dialog.get_by_role('heading', name='收藏好友', exact=True).is_visible())
        self.assertTrue(dialog.get_by_role('heading', name='助战列表', exact=True).is_visible())
        fresh = dialog.locator('.sup-card[data-cuid="51"]')
        self.assertEqual(fresh.locator('.hero-pic .hero-lv').inner_text(), '60')
        self.assertEqual(fresh.locator('.sup-meta').inner_text().splitlines(), ['新助战', 'UID 51'])
        self.assertEqual(dialog.locator('footer').inner_text(), '确认')
        self.assertFalse(dialog.get_by_role('button', name='关闭', exact=True).count())
        grade = fresh.locator('.hero-pic img.hero-grade')
        self.assertEqual(grade.get_attribute('src'), '/assets/potential/SS.png')
        self.page.wait_for_function("document.querySelector('.sup-card[data-cuid=\"51\"] img.hero-grade')?.naturalWidth > 0")
        self.assertTrue(fresh.locator('.hero-pic img:not(.hero-grade)').is_visible())
        for width in (320, 900):
            self.page.set_viewport_size({"width": width, "height": 700})
            self.assertTrue(fresh.evaluate("""item => {
                const row = item.getBoundingClientRect();
                const list = item.closest('.sup-friends').getBoundingClientRect();
                const portrait = item.querySelector('.hero-pic').getBoundingClientRect();
                return row.width === list.width && portrait.width === 46 && row.right <= innerWidth;
            }"""))
        fresh.locator('.sup-star').click()
        self.assertTrue(fresh.locator('.sup-star.on').is_visible())
        self.assertEqual(self.page.evaluate(query_count), 1)
        fresh.locator('.sup-pick').click()
        self.assertTrue(dialog.is_visible())
        self.assertEqual(fresh.locator('.sup-pick').get_attribute('aria-pressed'), 'true')
        self.assertTrue(fresh.evaluate("row => row.matches('.sel') && row.querySelector('.sup-pick').firstElementChild.matches('.hero-pic')"))
        self.assertEqual(story.locator('.support-current').inner_text(), '未选择')
        dialog.get_by_role('button', name='确认', exact=True).click()
        self.assertTrue(dialog.is_hidden())
        current = story.locator('.support-current.has-support')
        self.assertEqual(current.locator('.sup-nm').inner_text(), '新助战')
        self.assertEqual(current.locator('.sup-uid').inner_text(), 'UID 51')
        self.assertEqual(current.locator('.hero-lv').inner_text(), '60')
        self.assertEqual(current.locator('img.hero-grade').get_attribute('src'), '/assets/potential/SS.png')
        self.assertEqual(self.page.locator('#act-activity_scene .support-current').inner_text(), '未选择')
        for width, empty_height in empty_heights.items():
            self.page.set_viewport_size({"width": width, "height": 700})
            self.assertEqual(support_row.evaluate(row_height), empty_height)
        self.page.evaluate("mountMainStory()")
        self.assertEqual(current.locator('.sup-nm').inner_text(), '新助战')
        self.assertEqual(self.page.evaluate(query_count), 1)
        story.locator('.support-open').click()
        self.assertEqual(self.page.evaluate(query_count), 1)
        self.assertTrue(dialog.locator('.sup-card.sel[data-cuid="51"]').is_visible())
        fresh.locator('.sup-pick').click()
        self.assertFalse(dialog.locator('.sup-card.sel').count())
        self.page.mouse.click(2, 2)
        self.assertTrue(dialog.is_hidden())
        self.assertEqual(story.locator('.support-current').inner_text(), '未选择')
        self.assertEqual(self.errors, [])

    def test_main_story_reuses_in_flight_and_recent_supports_per_account(self):
        self.page.evaluate("holdSupports = true; mountMainStory()")
        story = self.page.locator('#main_story')
        toggle = story.locator('.shop-toggle')
        query_accounts = "calls.filter(c => c.path.startsWith('/api/activity/supports')).map(c => c.account)"
        toggle.click()
        self.page.evaluate("window.alphaSupports = finishSupports")
        toggle.click()
        toggle.click()
        self.assertEqual(self.page.evaluate(query_accounts), ['alpha'])

        self.page.evaluate("activeAccount = 'beta'; mountMainStory()")
        toggle.click()
        self.assertEqual(self.page.evaluate(query_accounts), ['alpha', 'beta'])
        self.page.evaluate("window.betaSupports = finishSupports; activeAccount = 'alpha'; mountMainStory()")
        self.assertEqual(toggle.get_attribute('aria-expanded'), 'true')
        story.locator('.support-open').click()
        self.assertIn('正在加载', story.locator('.support-status').inner_text())
        self.assertEqual(self.page.evaluate(query_accounts), ['alpha', 'beta'])
        self.page.evaluate("betaSupports.resolve({supports:[], favorites:[]}); alphaSupports.resolve(supportData)")
        story.locator('.sup-card[data-cuid="51"]').wait_for()
        self.assertEqual(self.page.evaluate("accountOptionCache('battleSupports', 'beta').supports"), [])
        story.locator('.support-confirm').click()
        toggle.click()
        toggle.click()
        self.assertEqual(self.page.evaluate(query_accounts), ['alpha', 'beta'])

        self.page.evaluate("accountOptionCache('battleSupportLoad').loadedAt -= 11_000; holdSupports = false")
        toggle.click()
        toggle.click()
        self.page.wait_for_function("accountOptionCache('battleSupportLoad').loadedAt !== null")
        self.assertEqual(self.page.evaluate(query_accounts), ['alpha', 'beta', 'alpha'])
        self.assertEqual(self.errors, [])

    def test_main_story_starts_with_saved_favorite_before_preload_finishes(self):
        self.page.evaluate("""holdSupports = true;
            values['ark_main_story_support::alpha'] = JSON.stringify({cuid:'42'}); mountMainStory();""")
        story = self.page.locator('#main_story')
        story.locator('.shop-toggle').click()
        trigger = story.locator('.support-open')
        start = story.locator('.main-story-start')
        current = story.locator('.support-current')
        self.page.wait_for_function("!document.querySelector('.main-story-start').disabled")
        self.assertEqual(trigger.inner_text(), '加载中')
        self.assertEqual(current.locator('.hero-lv').inner_text(), '50')
        for width in (320, 900):
            self.page.set_viewport_size({'width': width, 'height': 700})
            self.assertEqual(trigger.bounding_box()['height'], current.bounding_box()['height'])
        trigger.click()
        self.assertTrue(story.locator('.sup-card[data-cuid="42"].sel').is_visible())
        story.locator('.support-confirm').click()
        start.click()
        self.assertEqual(self.page.evaluate("calls.find(c => c.path === '/api/main-story/run').body.supportCuid"), '42')
        self.page.evaluate("""supportData.favorites[0].hero.level = 55;
            finishSupports.resolve(supportData);""")
        self.page.wait_for_function("document.querySelector('#main_story .support-current .hero-lv').textContent === '55'")
        self.assertEqual(trigger.inner_text(), '选择')
        self.page.evaluate("finishMainStory({ok:true})")
        self.assertEqual(self.errors, [])

    def test_main_story_clears_uncached_nonfavorite_and_pins_it_when_returned(self):
        self.page.evaluate("""holdSupports = true;
            values['ark_main_story_support::alpha'] = JSON.stringify({cuid:'51'}); mountMainStory();""")
        story = self.page.locator('#main_story')
        story.locator('.shop-toggle').click()
        self.page.wait_for_function("!document.querySelector('.main-story-start').disabled")
        self.assertEqual(story.locator('.support-current').inner_text(), '未选择')
        self.assertEqual(story.locator('.support-open').inner_text(), '加载中')
        story.locator('.main-story-start').click()
        self.assertIsNone(self.page.evaluate("calls.find(c => c.path === '/api/main-story/run').body.supportCuid"))
        self.page.evaluate("""finishMainStory({ok:true}); finishSupports.resolve({
            ...supportData, supports:[{...supportData.supports[0], cuid:'99'}, ...supportData.supports]});""")
        story.locator('.support-open').click()
        rows = story.locator('.support-list section').last.locator('.sup-card')
        self.assertEqual(rows.first.get_attribute('data-cuid'), '51')
        self.assertEqual(story.locator('.sup-card.sel').count(), 0)
        self.assertEqual(self.errors, [])

    def test_main_story_failed_preload_can_retry_in_dialog(self):
        self.page.evaluate("holdSupports = true; mountMainStory()")
        story = self.page.locator('#main_story')
        story.locator('.shop-toggle').click()
        story.locator('.support-open').click()
        self.page.evaluate("finishSupports.reject(new Error('offline'))")
        story.locator('.support-dialog').get_by_role('button', name='重试', exact=True).click()
        self.page.evaluate("finishSupports.resolve(supportData)")
        story.locator('.sup-card[data-cuid="51"]').wait_for()
        self.assertEqual(self.page.evaluate("calls.filter(c => c.path.startsWith('/api/activity/supports')).length"), 2)
        self.assertEqual(self.errors, [])

    def test_reopening_activity_support_dialog_reuses_in_flight_lookup(self):
        self.page.evaluate("holdSupports = true")
        self.page.click('.support-open')
        self.page.mouse.click(2, 2)
        self.page.click('.support-open')
        self.assertEqual(self.page.evaluate("calls.filter(c => c.path.startsWith('/api/activity/supports')).length"), 1)
        self.page.evaluate("finishSupports.resolve(supportData)")
        self.page.wait_for_selector('.sup-card[data-cuid="51"]')
        self.assertEqual(self.errors, [])

    def test_opening_rewards_directly_skips_support_lookup(self):
        self.page.evaluate("""() => {
          activeAccount='beta'; setActCfg({mode:'rewards'});
          setAccountPanelExpanded('manual:activity_scene',true); mount();
        }""")
        self.page.wait_for_selector('.act-story-tracks .reward-target')
        self.assertEqual(self.page.evaluate("calls.filter(c => c.account==='beta').map(c=>c.path)"),
                         ['/api/activity/rewards/options?account=beta'])

    def test_rewards_retry_and_sync_keep_current_content_visible(self):
        self.page.evaluate('failRewards = true')
        self.page.click('[data-act-mode="rewards"]')
        feedback = self.page.locator('.act-reward-feedback')
        retry = feedback.get_by_role('button', name='加载失败 · 重试')
        story_button = self.page.locator('[data-act-reward="story"]')
        retry.wait_for()
        self.assertTrue(story_button.is_disabled())
        self.page.evaluate('failRewards = false; holdRewards = true')
        retry.click()
        self.assertEqual(feedback.inner_text(), '加载中…')
        self.page.evaluate('holdRewards = false; finishRewards(structuredClone(REWARDS))')
        target = self.page.locator('.act-story-tracks .ready .reward-target')
        target.wait_for()
        layout_before = story_button.bounding_box()
        self.page.evaluate("failRewards = true; applyStateSyncMeta('alpha', {stateRevision:2});")
        retry = feedback.get_by_role('button', name='更新失败 · 重试')
        retry.wait_for()
        self.assertTrue(target.is_visible())
        self.assertEqual(story_button.bounding_box(), layout_before)
        self.assertTrue(story_button.is_enabled())

        self.page.evaluate('failRewards = false; holdRewards = true; window.previousRewards = structuredClone(REWARDS);')
        retry.click()
        self.page.evaluate("""() => {
            REWARDS.achievement.claimed = 2;
            applyStateSyncMeta('alpha', {stateRevision:3});
            holdRewards = false;
            finishRewards(previousRewards);
        }""")
        self.page.get_by_text('已领 2/3 · 1 项可领取', exact=True).wait_for()
        self.assertEqual(feedback.inner_text(), '')
        self.assertTrue(target.is_visible())
        self.assertEqual(self.errors, [])

    def test_rewards_tab_loads_counts_hides_battle_controls_and_claims_by_kind(self):
        self.page.click('[data-act-mode="rewards"]')
        self.assertEqual(self.page.evaluate('calls.at(-1).path'), '/api/activity/rewards/options?account=alpha')
        self.assertEqual(self.page.locator('.act-story-tracks .ready .reward-target').inner_text(), '1-1')
        self.assertEqual(self.page.locator('[data-act-reward-count="achievement"]').inner_text(), '已领 1/3 · 1 项可领取')
        self.page.click('.act-achievement-toggle')
        cells = self.page.locator('.act-achievement-table td')
        self.assertEqual(cells.all_text_contents(), ['可领取', '12/30', '✓ 已领取'])
        self.assertFalse(self.page.locator('.act-team-slot').is_visible())
        self.assertFalse(self.page.locator('.support-selection').is_visible())
        self.page.click('[data-act-reward="achievement"]')
        self.page.wait_for_function("calls.some(call => call.path === '/api/activity/rewards/claim')")
        call = self.page.evaluate("calls.find(call => call.path === '/api/activity/rewards/claim')")
        self.assertEqual(call['body'], {'account':'alpha','kind':'achievement'})
        self.assertEqual(cells.first.inner_text(), '✓ 已领取')
        self.assertFalse(self.page.locator('[data-act-reward="story"]').is_disabled())
        self.page.click('[data-act-reward="story"]')
        self.page.wait_for_selector('.act-story-tracks .claimed .reward-node svg')
        self.assertEqual(self.errors, [])


if __name__ == '__main__':
    unittest.main()
