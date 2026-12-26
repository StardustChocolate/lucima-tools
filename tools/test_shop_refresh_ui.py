"""Regression tests with both real shop widgets and deliberately late local responses."""
import unittest

from tools.test_shop_buy_targets import DIAMOND, ShopUIFixture


class ShopRefreshUITests(ShopUIFixture):
    manual_tasks = [DIAMOND, {"id": "star_source_shop", "name": "星源商店", "desc": "", "ui": "starshop"}]

    def setUp(self):
        super().setUp()
        self.page.evaluate("""() => {
          const nativeFetch = window.fetch.bind(window);
          const success = value => new Response(JSON.stringify(value), {status:200});
          window.ops = [];
          window.events = [];
          // 模拟不及时处理 abort 的传输层。即使迟到的响应最终成功，也不能写回新会话。
          window.fetch = (path, options = {}) => {
            const body = JSON.parse(options.body || '{}');
            if (path === '/api/diagnostics/shop') {
              events.push(body);
              return Promise.resolve(success({ok:true}));
            }
            if (path.startsWith('/api/roster?') || path.startsWith('/api/status?')) {
              const name = new URL(path, location.href).searchParams.get('account');
              const session = ACCOUNTS[name];
              return Promise.resolve(success({heroes:[], items:[], status:{name},
                inventoryEpoch:session.inventoryTargetEpoch, inventoryRevision:session.inventoryTargetRevision}));
            }
            if (path === '/api/status/refresh') return Promise.resolve(success({status:{name:body.account}, stateRevision:2}));
            if (path === '/api/accounts/logout' || path === '/api/accounts/delete') {
              if (window.failLogout) return Promise.reject(new Error('temporary failure'));
              return Promise.resolve(success({ok:true}));
            }
            if (path.startsWith('/api/shop/') || path.startsWith('/api/star-source/')) {
              const op = {path, body, signal:options.signal};
              ops.push(op);
              if (path.endsWith('/query') && !window.holdQuery) return Promise.resolve(success({ok:true}));
              return new Promise((resolve, reject) => {
                op.reply = data => resolve(success(data));
                op.networkError = detail => resolve(new Response(JSON.stringify({detail, networkError:true}), {status:500}));
                op.disconnect = () => reject(new TypeError('Failed to fetch'));
              });
            }
            return nativeFetch(path, options);
          };
          window.cards = (indexes = [2]) => ({
            ok:true, matches:indexes.map(shopIndex=>({shopIndex, setCN:'速度',slotCN:'武器'})),
            legendaryMatches:indexes.map(index=>({index, setCN:'速度',slotCN:'武器'})),
          });
          window.focusUser = email => {
            activeAccount=email;
            renderManualPanel(TASKS);
            showSection('manual');
            document.querySelectorAll('#shop-shop_diamond,#starshop-star_source_shop').forEach(root=>{
              if (root.querySelector('.shop-body').classList.contains('hidden')) root.querySelector('.shop-toggle').click();
            });
          };
          window.loginUser = (email, epoch) => {
            rememberAccount({account:email,status:{name:email},inventoryEpoch:epoch,stateRevision:1});
            focusUser(email);
          };
          window.star = () => ACCOUNTS.first?.shopRuns?.star_source_shop;
          window.secret = () => ACCOUNTS.first?.shopRuns?.shop_diamond;
          requestDelayRuntime={enabled:false};
          loginUser('first','original');
          setShopCfg({legOn:true, count:3});
          setStarSourceShopCfg({count:3});
          focusUser('first');
        }""")

    def click(self, selector):
        self.page.locator(selector).first.click()

    def wait(self, expression):
        self.page.wait_for_function(expression)

    def start_star(self):
        # 星源商店先异步查询再刷新。点击完成时可能还只有查询请求。
        first = self.page.evaluate("ops.length")
        self.click(".star-source-start")
        self.wait(f"ops[{first + 1}]?.path === '/api/star-source/refresh'")

    def relogin(self, method="accLogout"):
        self.page.evaluate(f"""async () => {{
            const oldRoot = $('starshop-star_source_shop');
            await {method}('first');
            if (oldRoot.isConnected) await new Promise(resolve => {{
              const observer = new MutationObserver(() => {{observer.disconnect();resolve()}});
              observer.observe($('taskList'), {{childList:true}});
            }});
            loginUser('first','new');
        }}""")

    def show_hold(self, refreshed=False, cards=False):
        self.click(".shop-start")
        self.page.evaluate("""([refreshed, matches]) => {
          const hold = {id:"first-hold", names:"招募契约 ×5", note:"需 184,000 金币，还差 64,000",
                        message:"金币不足，已保留招募契约 ×5，需 184,000 金币，还差 64,000，暂停刷新", manualIds:["5"]};
          ops[0].reply({...(matches ? window.cards() : {}), ok:true, hold, refreshed, shelfId:"first-shelf",
            status:{name:'first'}, nextClaims:{shop_free:{ready:false, waiting:"有待购商品，已暂停刷新", hold}}});
        }""", [refreshed, cards])
        self.wait("!secret().running")

    def test_switching_schemes_does_not_query_or_refresh_either_shop(self):
        for rebuild in (False, True):
            if rebuild:
                self.page.evaluate("refreshFilterSchemeDropdowns()")
            for selector in (".shop-equip-scheme", ".star-source-scheme"):
                self.click(selector + " .dd-btn")
                self.click(selector + " .dd-opt:not(.sel)")
                selected = self.page.locator(selector).get_attribute("data-val")
                getter = "getShopCfg" if selector == ".shop-equip-scheme" else "getStarSourceShopCfg"
                self.assertEqual(self.page.evaluate(f"{getter}().schemeId"), selected)
        self.assertEqual(self.page.evaluate("ops.length"), 0)

    def test_hold_shows_on_both_entries_and_skip_does_not_spend(self):
        self.show_hold()
        manual = self.page.locator("#shop-shop_diamond")
        self.assertIn("已刷新 0 次", manual.locator(".star-source-card-area").inner_text())
        self.assertIn("招募契约 ×5", manual.locator(".shop-hold").inner_text())
        self.assertIn("还差 64,000", manual.locator(".shop-hold").inner_text())
        self.assertNotIn("无目标道具", self.page.evaluate("activeAcc().logHtml"))
        self.assertTrue(manual.locator(".shop-start").is_enabled())
        self.assertTrue(manual.evaluate("(el) => el.scrollWidth <= el.clientWidth"))
        self.page.evaluate("focusUser('second')")
        self.assertFalse(manual.locator(".shop-hold").is_visible())
        self.page.evaluate("focusUser('first'); showSection('auto'); renderAutoPanel(TOGGLE_TASKS)")
        self.click("#auto-shop_free .shop-free-toggle")
        auto = self.page.locator("#auto-shop_free")
        self.assertIn("184,000", auto.locator(".shop-hold").inner_text())
        self.assertTrue(auto.evaluate("(el) => el.scrollWidth <= el.clientWidth"))
        self.click("#auto-shop_free .shop-hold-skip")
        self.assertTrue(auto.locator(".shop-hold-skip").is_disabled())
        self.assertEqual(self.page.evaluate("ops.map(o=>o.path)"), ["/api/shop/reset", "/api/shop/release"])
        self.assertEqual(self.page.evaluate("ops[1].body"), {
            "account": "first", "holdId": "first-hold", "shopRun":{"epoch":"original", "revision":1}})
        self.page.evaluate("ops[1].reply({ok:true,status:{name:'first'},nextClaims:{shop_free:{ready:false}}})")
        self.wait("!activeAcc().shopReleasing")
        self.assertFalse(auto.locator(".shop-hold").is_visible())
        self.page.evaluate("focusUser('first')")
        self.assertFalse(manual.locator(".shop-hold").is_visible())
        self.assertEqual(self.page.evaluate("ops.length"), 2)

    def test_paid_pause_keeps_manual_equipment_and_resume_counts_only_real_refreshes(self):
        self.show_hold(refreshed=True, cards=True)
        self.assertIn("已完成 1 次刷新", self.page.evaluate("activeAcc().logHtml"))
        self.assertTrue(self.page.locator(".secret-shop-buy").is_enabled())
        self.assertFalse(self.page.evaluate("!!secret().pending"))
        self.click(".secret-shop-skip")
        self.assertTrue(self.page.locator("#shop-shop_diamond .shop-hold").is_visible())
        self.page.evaluate("setShopCfg({count:2})")
        self.click(".shop-start")
        self.page.evaluate("""ops[1].reply({ok:true,refreshed:true,preBoughtLines:["补购 5招募契约"],
            bought:{"5":5},status:{name:"first"},nextClaims:{shop_free:{ready:false}}})""")
        self.wait("ops.length===3")
        self.page.evaluate("ops[2].reply({ok:true,refreshed:true})")
        self.wait("!secret().running")
        self.assertEqual(self.page.evaluate("ops.map(o=>o.body.shopRun.round)"), [1, 1, 2])
        self.assertIn("补购 5招募契约", self.page.evaluate("activeAcc().logHtml"))
        self.assertIn("已完成 2 次刷新，共获取 5招募契约", self.page.evaluate("activeAcc().logHtml"))
        self.assertFalse(self.page.locator("#shop-shop_diamond .shop-hold").is_visible())

    def test_deselect_only_releases_unchecked_manual_hold_and_late_reply_cannot_repaint(self):
        self.show_hold()
        self.click('#shop-shop_diamond label:has(> input[data-shop-target="mystery"])')
        self.assertEqual(self.page.evaluate("ops.length"), 1)
        self.click('#shop-shop_diamond label:has(> input[data-shop-target="recruit"])')
        self.assertEqual(self.page.evaluate("ops[1].path"), "/api/shop/release")
        self.assertNotIn("5", self.page.evaluate("ops[1].body.wanted"))
        self.page.evaluate("manualRefresh()")
        self.page.evaluate("""ops[1].reply({ok:true,status:{name:'old'},nextClaims:{shop_free:{hold:{id:'stale'}}}})""")
        self.wait("!activeAcc().shopReleasing")
        self.assertEqual(self.page.evaluate("activeAcc().name"), "first")
        self.assertFalse(self.page.locator("#shop-shop_diamond .shop-hold").is_visible())

    def test_logout_while_both_shops_wait_and_restart(self):
        self.start_star()
        self.click(".shop-start")
        self.page.evaluate("ops[1].reply(cards()); ops[2].reply(cards())")
        self.wait("!!star().pending && !!secret().pending")
        self.page.evaluate("window.previous = [star(),secret()]")
        self.relogin()
        self.assertTrue(self.page.evaluate("previous.every(r => !r.running && !r.pending && !r.requests.size)"))
        for selector in (".star-source-start", ".shop-start"):
            self.assertTrue(self.page.locator(selector).is_enabled())
            self.assertIn("开始刷新", self.page.locator(selector).inner_text())
        self.assertEqual(0, self.page.locator('.star-source-card-item').count())
        self.assertNotIn("等待刷新结果", self.page.locator("#starSourceArea-star_source_shop").inner_text())
        self.start_star()
        self.click(".shop-start")
        self.page.evaluate("ops[4].reply(cards()); ops[5].reply(cards())")
        self.wait("!!star().pending && !!secret().pending")
        self.click(".star-source-start")
        self.click(".shop-start")
        self.wait("!star().running && !secret().running")
        self.assertEqual(self.page.evaluate("ops.map(o=>o.body.shopRun.epoch)"), ["original"]*3 + ["new"]*3)
        self.assertTrue(self.page.evaluate("events.every(e=>!('account' in e || 'epoch' in e))"))
        self.assertEqual(2, self.page.evaluate("events.filter(e=>e.event==='logout' && e.waiting).length"))

    def test_log_tail_tracks_decision_purchase_delay_and_stop_without_replacement(self):
        self.page.evaluate("""() => {
            clearInterval(autoLogTimer);
            waitRequestDelayBetweenIterations = i => i === 1 ? Promise.resolve()
                : new Promise(resolve => {window.nextRound = resolve});
        }""")
        self.click(".shop-start")
        self.wait("ops.length === 1")
        self.page.evaluate("""() => {
            window.tails = [...document.querySelectorAll('.log-task')];
            ops[0].reply(cards([2, 5]));
        }""")
        self.wait("!!secret().pending")
        label = self.page.locator("#log .log-task-label")
        self.assertEqual(label.text_content(), "秘密商店 · 第 1/3 次 · 等待选择")
        self.click('.secret-shop-buy[data-shelf-index="2"]')
        self.assertEqual(label.text_content(), "秘密商店 · 第 1/3 次 · 购买装备")
        self.page.evaluate("ops[1].reply({ok:true})")
        self.wait("!secret().requests.size")
        self.assertIn("等待选择", label.text_content())
        self.click(".secret-shop-skip")
        self.wait("!!window.nextRound")
        self.page.evaluate("taskLog.poll(activeAcc())({taskStatus:null})")
        self.assertEqual(label.text_content(), "秘密商店 · 第 1/3 次")
        self.page.evaluate("nextRound()")
        self.wait("ops.length === 3")
        self.assertEqual(label.text_content(), "秘密商店 · 第 2/3 次")
        self.click(".shop-start")
        self.assertTrue(self.page.evaluate("tails.length === 2 && tails.every(t => t.isConnected)"))
        self.page.evaluate("ops[2].reply({ok:true})")
        self.wait("!secret().running")
        self.assertEqual(self.page.locator(".log-task").count(), 0)

    def test_switching_accounts_retains_matches_and_separate_stop_buttons(self):
        self.start_star()
        self.page.evaluate("focusUser('second'); ops[1].reply(cards())")
        self.wait("!!star().pending")
        self.assertEqual(0, self.page.locator('.star-source-card-item').count())
        self.start_star()
        self.page.evaluate("focusUser('first')")
        self.assertTrue(self.page.locator(".star-source-skip").is_visible())
        self.click(".star-source-start")
        self.wait("!star().running")
        self.page.evaluate("focusUser('second')")
        self.assertEqual("停止", self.page.locator(".star-source-start").inner_text())
        self.click(".star-source-start")
        self.page.evaluate("ops[3].reply({ok:true})")
        self.wait("!ACCOUNTS.second.shopRuns.star_source_shop.running")
        self.assertEqual(["first","first","second","second"], self.page.evaluate("ops.map(op=>op.body.account)"))

    def test_delete_during_purchases_does_not_resolve_new_choice(self):
        self.click(".shop-start")
        self.page.evaluate("ops[0].reply(cards([1,5]))")
        self.click('.secret-shop-buy[data-shelf-index="5"]')
        self.click('.secret-shop-buy[data-shelf-index="1"]')
        self.relogin("accDelete")
        self.click(".shop-start")
        self.page.evaluate("ops[3].reply(cards([5]))")
        self.wait("!!secret().pending")
        self.page.evaluate("""async () => {
          ops[1].reply({ok:true,status:{name:'stale'},connection:{connected:false}});
          ops[2].reply({ok:false,detail:'stale'});
          await new Promise(r=>setTimeout(r,0));
        }""")
        self.assertTrue(self.page.evaluate("ops[1].signal.aborted && ops[2].signal.aborted"))
        self.assertTrue(self.page.evaluate("!!secret().pending && activeAcc().name==='first' && activeAcc().connection.connected"))
        self.assertNotIn("stale", self.page.evaluate("activeAcc().logHtml"))
        self.assertEqual(4, self.page.evaluate("ops.length"))
        self.assertTrue(self.page.locator('.secret-shop-buy').is_enabled())
        self.click(".shop-start")

    def test_replacing_account_during_query_or_refresh_ignores_late_responses(self):
        self.page.evaluate("window.holdQuery=true")
        self.click(".star-source-start")
        self.click(".shop-start")
        self.page.evaluate("loginUser('first','new'); window.holdQuery=false")
        self.start_star()
        self.click(".shop-start")
        self.page.evaluate("""async () => {
          ops[0].reply({ok:true, connection:{connected:false}});
          ops[1].reply(cards());
          await new Promise(r=>setTimeout(r,0));
        }""")
        self.assertEqual(5, self.page.evaluate("ops.length"))
        self.assertTrue(self.page.evaluate("star().running && secret().running && !secret().pending && activeAcc().connection.connected"))
        self.page.evaluate("ops[3].reply(cards()); ops[4].reply(cards())")
        self.wait("!!secret().pending && !!star().pending")
        self.click(".star-source-start")
        self.click(".shop-start")

    def test_concurrent_purchases_finish_before_stop_and_preserve_results(self):
        self.click(".shop-start")
        self.page.evaluate("ops[0].reply(cards([1,5]))")
        self.click('.secret-shop-buy[data-shelf-index="5"]')
        self.click('.secret-shop-buy[data-shelf-index="1"]')
        self.click(".shop-start")
        self.page.evaluate("ops[2].reply({ok:true})")
        self.wait("secret().requests.size===1")
        self.assertEqual("停止中…", self.page.locator(".shop-start").inner_text())
        self.assertTrue(self.page.locator('.secret-shop-skip').is_disabled())
        self.page.evaluate("ops[1].reply({ok:false,detail:'购买失败'})")
        self.wait("!secret().running")
        self.assertEqual([5, 1], self.page.evaluate("ops.slice(1).map(o=>o.body.index)"))
        self.assertEqual("已购买", self.page.locator('[data-shelf-index="1"]').inner_text())
        self.assertIn("失败", self.page.locator(".star-source-card-error").inner_text())
        self.click(".secret-shop-skip")
        self.assertEqual(0, self.page.locator('.star-source-card-item').count())

    def test_timeout_recovers_without_retrying_or_timing_out_a_human_choice(self):
        self.page.clock.install()
        self.start_star()
        self.click(".shop-start")
        self.page.evaluate("ops[2].reply(cards())")
        self.wait("!!secret().pending")
        self.click(".star-source-start")
        self.page.clock.fast_forward(91000)
        self.wait("!star().running")
        self.assertTrue(self.page.evaluate("ops[1].signal.aborted && !!secret().pending"))
        self.assertIn("超时", self.page.locator("#starSourceArea-star_source_shop").inner_text())
        self.assertTrue(self.page.locator('.star-source-start').is_enabled())
        self.click(".secret-shop-buy")
        self.page.clock.fast_forward(91000)
        self.wait("!secret().running && !secret().pending")
        self.assertTrue(self.page.locator(".secret-shop-buy").is_disabled())
        self.assertEqual("待核对", self.page.locator(".secret-shop-buy").inner_text())
        self.assertTrue(self.page.locator(".shop-start").is_enabled())
        self.assertEqual(4, self.page.evaluate("ops.length"))
        self.assertEqual(2, self.page.evaluate("events.filter(e=>e.event==='timeout').length"))
        self.page.evaluate("ops[1].reply(cards()); ops[3].reply({ok:true,status:{name:'late'}})")
        self.start_star()
        self.assertEqual(6, self.page.evaluate("ops.length"))
        self.assertTrue(self.page.evaluate("activeAcc().name==='first' && star().running && !star().pending"))

    def test_waiting_longer_than_network_timeout_is_cancelled_without_an_extra_refresh(self):
        self.page.clock.install()
        self.click(".shop-start")
        self.page.evaluate("window.waitId = ops[0].body.shopRun.requestId")
        for _ in range(3):
            self.page.clock.fast_forward(60000)
            self.page.evaluate("shopRefresh.observeWaiting(activeAcc(), [waitId])")
        self.assertTrue(self.page.evaluate("secret().running && !ops[0].signal.aborted"))
        with self.page.expect_request("**/api/tasks/cancel-wait") as stop:
            self.click(".shop-start")
        self.assertEqual(stop.value.post_data_json["requestIds"], [self.page.evaluate("waitId")])
        self.page.evaluate("ops[0].reply({ok:false, cancelled:true})")
        self.wait("!secret().running")
        self.assertIn("已刷新 0 次", self.page.locator("#shop-shop_diamond .star-source-card-area").inner_text())
        self.assertEqual(self.page.evaluate("ops.length"), 1)
        self.assertFalse(self.page.evaluate("events.some(e=>e.event==='timeout')"))

    def test_buy_uses_shelf_from_matching_refresh_and_unique_operation_id(self):
        self.click(".shop-start")
        self.page.evaluate("ops[0].reply({...cards(),shelfId:'shelf-A'})")
        self.click(".secret-shop-buy")
        self.assertEqual(self.page.evaluate("ops[1].body.shopRun.shelfId"), "shelf-A")
        self.assertTrue(self.page.evaluate("ops[1].body.shopRun.requestId!==ops[0].body.shopRun.requestId"))
        self.page.evaluate("ops[1].reply({ok:false,detail:'货架已变化'})")
        self.wait("!!secret().pending && !secret().requests.size")
        self.click(".shop-start")
        self.wait("!secret().running")
        self.assertEqual(self.page.evaluate("ops.length"), 2)

    def test_manual_purchase_after_stop_is_cancelled_once_on_logout(self):
        self.click(".shop-start")
        self.page.evaluate("ops[0].reply({...cards(),shelfId:'shelf-A'})")
        self.wait("!!secret().pending")
        self.click(".shop-start")
        self.wait("!secret().running")
        self.click(".secret-shop-buy")
        self.wait("secret().requests.size===1")
        self.page.evaluate("""() => {
          const fetchBefore = window.fetch;
          window.cancels = [];
          window.fetch = (path, options) => {
            if (path === '/api/tasks/cancel-wait') {
              cancels.push({body:JSON.parse(options.body), disposed:!activeAcc()?.shopRuns});
            }
            return fetchBefore(path, options);
          };
        }""")
        self.relogin()
        self.assertEqual(self.page.evaluate("cancels"), [
            {"body": {"account": "first", "requestIds": [self.page.evaluate("ops[1].body.shopRun.requestId")]},
             "disposed": False}])
        self.assertTrue(self.page.evaluate("ops[1].signal.aborted"))

    def test_logout_during_delay_does_not_issue_an_extra_refresh(self):
        self.page.clock.install()
        self.page.evaluate("requestDelayRuntime={enabled:true,ms:60000,jitter:0}")
        self.click(".shop-start")
        self.page.evaluate("ops[0].reply({ok:true})")
        self.wait("!secret().requests.size && secret().running")
        self.relogin()
        self.page.clock.fast_forward(65000)
        self.assertEqual(1, self.page.evaluate("ops.length"))
        self.assertTrue(self.page.locator('.shop-start').is_enabled())

    def test_network_purchase_failure_keeps_the_warning_and_original_error(self):
        self.start_star()
        self.page.evaluate("ops[1].reply(cards())")
        self.click(".star-source-buy")
        self.page.evaluate("ops[2].networkError('网络连接异常：<peer> reset')")
        self.wait("!star().running && !star().pending")
        self.assertIn("购买结果未确认，网络连接异常：<peer> reset，请先核对商店状态",
                      self.page.locator("#log").text_content())
        self.assertEqual("待核对", self.page.locator(".star-source-buy").inner_text())
        self.assertEqual(3, self.page.evaluate("ops.length"))

    def test_purchase_with_unknown_outcome_does_not_retry_or_advance(self):
        self.start_star()
        self.page.evaluate("ops[1].reply(cards())")
        self.click(".star-source-buy")
        self.page.evaluate("ops[2].disconnect()")
        self.wait("!star().running && !star().pending")
        self.assertEqual("待核对", self.page.locator(".star-source-buy").inner_text())
        self.assertTrue(self.page.locator(".star-source-buy").is_disabled())
        self.assertIn("未确认", self.page.locator(".star-source-card-error").inner_text())
        self.assertEqual(3, self.page.evaluate("ops.length"))

    def test_failed_logout_preserves_choice_and_allows_restart(self):
        self.start_star()
        self.page.evaluate("ops[1].reply(cards())")
        self.wait("!!star().pending")
        self.page.evaluate("window.failLogout=true; accLogout('first')")
        self.wait("!star().running && !activeAcc().removing")
        self.assertTrue(self.page.locator('.star-source-buy').is_enabled())
        self.start_star()
        self.assertEqual(4, self.page.evaluate("ops.length"))

    def test_relogin_clears_free_shop_cards_and_ignores_late_purchase_and_old_logs(self):
        self.page.evaluate("""() => {
            clearInterval(autoLogTimer);
            showSection('auto');
            renderAutoPanel(TOGGLE_TASKS);
            window.freeResult = (revision, id) => ({
              ...cards(), id:'shop_free', name:'秘密商店', equipmentMode:'display',
              shelfId:id, stateRevision:revision, lines:[id]
            });
            handleAutoTaskResult(freeResult(1,'old-shelf'));
            handleAutoTaskResult(freeResult(1,'second-shelf'), '巡检·', 'second');
        }""")
        self.click("#auto-shop_free .shop-free-toggle")
        self.click(".shop-free-buy")
        self.assertEqual(self.page.evaluate("ops[0].body.shopRun.shelfId"), "old-shelf")
        self.page.evaluate("manualRefresh()")
        self.assertTrue(self.page.locator(".shop-free-results .card-empty").is_visible())
        self.assertFalse(self.page.evaluate("!!activeAcc().freeShopResult"))
        self.assertEqual(self.page.evaluate("ACCOUNTS.second.freeShopResult.shelfId"), "second-shelf")
        self.page.evaluate("""async () => {
            ops[0].reply({ok:true});
            await new Promise(resolve => setTimeout(resolve,0));
            handleAutoTaskResult(freeResult(1,'delayed-old-shelf'));
            renderAutoPanel(TOGGLE_TASKS);
        }""")
        self.assertIn("delayed-old-shelf", self.page.evaluate("activeAcc().logHtml"))
        self.assertEqual(self.page.locator('.shop-free-buy').count(), 0)
        self.page.evaluate("""() => {
            handleAutoTaskResult(freeResult(2,'current-shelf'));
            applyStateSyncMeta('first',{stateRevision:2});
            applyStateSyncMeta('second',{stateRevision:2});
            handleAutoTaskResult(freeResult(1,'stale-after-current'));
        }""")
        self.assertEqual(self.page.locator('.shop-free-buy').count(), 1)
        self.assertEqual(self.page.evaluate("activeAcc().freeShopResult.shelfId"), "current-shelf")
        self.assertFalse(self.page.evaluate("!!ACCOUNTS.second.freeShopResult"))

    def test_manual_relogin_retires_stale_shelf_and_uses_new_revision(self):
        self.start_star()
        self.page.evaluate("ops[1].reply(cards())")
        self.wait("!!star().pending")
        self.page.evaluate("manualRefresh()")
        self.assertEqual(0, self.page.locator('.star-source-card-item').count())
        self.start_star()
        self.assertEqual(2, self.page.evaluate("ops[3].body.shopRun.revision"))
        self.assertTrue(self.page.evaluate("star().running && !star().pending"))


if __name__ == "__main__":
    unittest.main()
