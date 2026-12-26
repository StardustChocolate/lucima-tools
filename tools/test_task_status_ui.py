"""Run both log surfaces with local, per-account status snapshots."""
from tools.test_shop_buy_targets import ShopUIFixture


class TaskStatusUITests(ShopUIFixture):
    def setUp(self):
        super().setUp()
        self.page.evaluate("""() => {
            clearInterval(autoLogTimer);
            for (const account of Object.values(ACCOUNTS)) account.activationStarted = true;
            const previous = window.fetch;
            window.statusByAccount = {
                first: {name:"深渊重复战斗",stage:"第 32 场",step:"下半场",elapsedMs:18000,waiting:3},
                second: {name:"邮件领取",stage:"",step:"同步邮箱",elapsedMs:3200,waiting:0}
            };
            window.fetch = (url, options) => {
                if (url.startsWith('/api/logs/auto?')) {
                    const email = new URL(url, location.href).searchParams.get('account');
                    return Promise.resolve(new Response(JSON.stringify({
                        entries:[],logSeq:0,taskStatus:statusByAccount[email]
                    })));
                }
                if (url.startsWith('/api/roster?')) return Promise.resolve(new Response('{"heroes":[],"items":[]}'));
                return previous(url, options);
            };
            $('clearLogBtn').click();
        }""")

    def test_network_details_are_literal_text_in_both_logs(self):
        self.page.evaluate("""async () => {
            const previous = window.fetch;
            window.fetch = async path => new Response(JSON.stringify({
                networkError:true, detail:"网络连接异常：Server disconnected <peer> & reset"
            }), {status:500});
            try {
                await api("/api/activity/run", {account:"first"});
            } catch (error) {
                activeAcc().resourceGauges = {stamina:{current:757}};
                logSweepSummary("first", "活动关卡", null, 2, 5, sweepFailure(error));
            } finally {
                window.fetch = previous;
            }
            handleAutoTaskResult({name:"邮件领取", ok:false,
                lines:["邮件查询失败，网络连接异常：<host> & reset"]}, "巡检·", "first");
        }""")
        for view in ("#log", "#bottomLog"):
            self.assertEqual(self.page.locator(view + " .l-err").all_text_contents(), [
                "[活动关卡] 扫荡失败，网络连接异常：Server disconnected <peer> & reset，已完成 2/5 次，剩余体力 757（上次同步）",
                "[巡检·邮件领取] 邮件查询失败，网络连接异常：<host> & reset",
            ])

    def test_relogin_log_and_new_snapshot_share_one_status_read(self):
        reads = self.page.evaluate("""async () => {
            const previous = window.fetch, reads = [];
            window.fetch = (url, options) => {
                if (url.startsWith('/api/logs/auto?account=first&')) {
                    const result = {id:'auto_relogin', name:'自动重登', ok:true, detail:'已重新登录'};
                    return Promise.resolve(new Response(JSON.stringify({
                        entries:[{result, prefix:'自动·'}], logSeq:1, stateRevision:2
                    })));
                }
                if (url.startsWith('/api/status?')) {
                    reads.push(new URL(url, location.href).searchParams.get('account'));
                    return Promise.resolve(new Response('{"status":{},"stateRevision":2}'));
                }
                return previous(url, options);
            };
            await pollAutoLogs();
            return reads;
        }""")
        self.assertEqual(reads, ["first"])

    def test_tail_is_transient_and_new_messages_precede_it(self):
        self.page.evaluate('pollAutoLogs()')
        self.assertTrue(self.page.evaluate("logUnread === 0 && ACCOUNTS.second.logUnread === 0"))
        self.page.evaluate('logTo("first", "获得 1 件装备", "ok")')
        self.assertEqual(self.page.evaluate('logUnread'), 1)
        for view in ('#log', '#bottomLog'):
            self.assertEqual(self.page.locator(view + ' .log-task').count(), 1)
            self.assertEqual(self.page.locator(view + ' .log-task-label').text_content(), '深渊重复战斗 · 第 32 场 · 下半场')
            self.assertIn('18s · 3 项等待', self.page.locator(view + ' .log-task-meta').text_content())
            self.assertTrue(self.page.locator(view).evaluate(
                'node => node.lastElementChild.matches(".log-task") && node.innerText.indexOf("获得") < node.innerText.indexOf("深渊")'))
        self.assertNotIn("深渊", self.page.evaluate("activeAcc().logHtml"))
        self.page.evaluate("""async () => {
            statusByAccount.first.elapsedMs = 72500;
            await pollAutoLogs();
            $('clearLogBtn').click();
        }""")
        self.assertEqual(self.page.locator('.log-task').count(), 2)
        self.assertIn('1m 12s', self.page.locator('#log').text_content())
        self.assertNotIn('获得', self.page.locator('#log').text_content())
        self.assertFalse(self.page.evaluate("activeAcc().logHtml || logUnread"))
        self.page.evaluate("statusByAccount.first = null; pollAutoLogs()")
        self.assertEqual(self.page.locator('.log-task').count(), 0)

    def test_thirty_sweeps_keep_both_tails_through_gaps_and_other_tasks(self):
        observed = self.page.evaluate("""async () => {
            showSection('logs');
            const hunt = {id:'hunt_sweep', name:'讨伐扫荡', sweepKind:'hunt', desc:''};
            TASKS.push(hunt);
            setSweepCfg(hunt.id, {sceneId:'A', teamId:'T', count:30});
            $('taskList').insertAdjacentHTML('beforeend', renderSweepWidget(hunt));
            const before = window.fetch;
            const views = [$('log'), $('bottomLog')];
            const text = () => views[0].querySelector('.log-task-label')?.textContent;
            const meta = () => views[0].querySelector('.log-task-meta')?.textContent;
            const samples = {rounds:[], gaps:[], stable:true};
            let tails, elapsed = 0;
            const realNow = performance.now.bind(performance);
            performance.now = () => realNow() + elapsed;
            const check = () => {
                samples.stable &&= views.every((view,i) => tails[i] === view.lastElementChild &&
                    tails[i].isConnected && tails[i].textContent === tails[0].textContent);
            };
            waitRequestDelayBetweenIterations = async round => {
                if (round === 1) {
                    tails = views.map(view => view.querySelector('.log-task'));
                    return;
                }
                statusByAccount.first = null;
                await pollAutoLogs();
                await pollAutoLogs();
                check();
                samples.gaps.push(text());
                if (round !== 2) return;
                statusByAccount.first = {name:'邮件领取', step:'领取附件', elapsedMs:1200, waiting:1};
                await pollAutoLogs();
                samples.other = [text(), meta()];
                check();
                elapsed += 65000;
                statusByAccount.first = null;
                await pollAutoLogs();
                samples.resumed = [text(),meta()];
                check();
            };
            window.fetch = async (path, options) => {
                if (path !== '/api/sweep/run') return before(path,options);
                const {sweepRun:{round}} = JSON.parse(options.body);
                statusByAccount.first = {name:hunt.name, stage:'第 '+round+' 次', elapsedMs:50};
                await pollAutoLogs();
                check();
                samples.rounds.push(text());
                return new Response(JSON.stringify({ok:true,detail:'获得金币'}));
            };
            await runSweep(hunt.id);
            samples.logs = $('log').querySelectorAll('.l-time').length;
            samples.finished = !document.querySelector('.log-task');
            return samples;
        }""")
        labels = [f"讨伐扫荡 · 第 {i}/30 次" for i in range(1, 31)]
        self.assertEqual(observed["rounds"], labels)
        self.assertEqual(observed["gaps"], labels[:-1])
        self.assertEqual(observed["other"], ["邮件领取 · 领取附件", "1s · 1 项等待"])
        self.assertEqual(observed["resumed"][0], labels[0])
        self.assertTrue(observed["resumed"][1].startswith("1m "))
        self.assertTrue(observed["stable"] and observed["finished"])
        self.assertEqual(observed["logs"], 32)

    def test_overlapping_batches_ignore_late_poll_and_old_session_cleanup(self):
        states = self.page.evaluate("""async () => {
            const account = activeAcc(), labels = [];
            const record = () => labels.push($('log').querySelector('.log-task-label')?.textContent || null);
            const first = taskLog.start('first', '讨伐扫荡', 30);
            first.progress(8);
            const second = taskLog.start('first', '元素探索', 10);
            second.progress(3);
            const tail = $('log').querySelector('.log-task');
            statusByAccount.first = {name:'讨伐扫荡',stage:'第 8 次',step:'结算'};
            await pollAutoLogs();
            record();
            const late = taskLog.poll(account);
            first.finish();
            record();
            late({taskStatus:statusByAccount.first});
            record();
            if (!tail.isConnected) throw new Error('replaced tail');
            const lateEnd = taskLog.poll(account);
            second.finish();
            record();
            lateEnd({taskStatus:{name:'元素探索'}});
            record();
            const old = taskLog.start('first', '装备制作活动', 5);
            const oldReply = taskLog.poll(account);
            taskLog.reset(account);
            const fresh = taskLog.start('first', '装备制作活动', 8);
            fresh.progress(1);
            old.progress(4);
            old.finish();
            oldReply({taskStatus:{name:'旧任务'}});
            record();
            fresh.finish();
            record();
            return labels;
        }""")
        self.assertEqual(states, ["讨伐扫荡 · 第 8/30 次 · 结算", "元素探索 · 第 3/10 次",
                                  "元素探索 · 第 3/10 次", None, None, "装备制作活动 · 第 1/8 次", None])

    def test_backend_jobs_keep_the_row_between_stages_and_clear_on_completion(self):
        states = self.page.evaluate("""() => {
            const account = activeAcc(), labels = [];
            const sample = data => {
                taskLog.poll(account)(data);
                labels.push($('bottomLog').querySelector('.log-task-label')?.textContent || null);
            };
            const repeat = {running:true,mode:'repeat',completed:2,repeatCount:30};
            sample({abyssBattle:repeat,taskStatus:{name:'深渊重复战斗',stage:'第 3 场',step:'上半场'}});
            sample({abyssBattle:{...repeat,completed:3}});
            sample({abyssBattle:{running:false},mainStoryRunning:true,mainStoryStage:{name:'6-4'}});
            sample({mainStoryRunning:false,activityProgress:{running:true,progress:{stageName:'困难'}}});
            sample({activityProgress:{running:false}});
            applyGachaJob('first',{id:'g',running:true,requested:10,completed:3});
            sample({taskStatus:{name:'自动抽卡',stage:'第 4 抽'}});
            applyGachaJob('first',{id:'g',running:true,requested:10,completed:4});
            sample({taskStatus:null});
            applyGachaJob('first',{id:'g',running:false,requested:10,completed:4});
            sample({});
            return labels;
        }""")
        self.assertEqual(states, ["深渊重复战斗 · 第 3/30 场 · 上半场", "深渊重复战斗 · 第 3/30 场",
                                  "主线自动推关 · 6-4", "活动自动推关 · 困难", None,
                                  "自动抽卡 · 第 4/10 抽", "自动抽卡 · 第 4/10 抽", None])

    def test_cleanup_and_account_switch_resume_the_correct_batch(self):
        states = self.page.evaluate("""async () => {
            const labels = [];
            const record = () => labels.push($('log').querySelector('.log-task-label')?.textContent || null);
            const run = taskLog.start('first', '活动扫荡', 5);
            run.progress(4);
            const other = taskLog.start('second', '元素探索', 8);
            other.progress(1);
            record();
            switchAccount('second');
            run.progress(5);
            record();
            switchAccount('first');
            other.finish();
            record();
            for (const name of ['清理紧急任务', '装备自动分解']) {
                run.progress(null, name);
                statusByAccount.first = {name, elapsedMs:400};
                await pollAutoLogs();
                record();
            }
            run.finish();
            record();
            return labels;
        }""")
        self.assertEqual(states, ["活动扫荡 · 第 4/5 次", "元素探索 · 第 1/8 次",
                                  "活动扫荡 · 第 5/5 次", "活动扫荡 · 第 5/5 次 · 清理紧急任务",
                                  "活动扫荡 · 第 5/5 次 · 装备自动分解", None])

    def test_both_views_switch_accounts_and_preserve_scroll_position(self):
        self.page.evaluate("""async () => {
            await pollAutoLogs();
            switchAccount('second');
            showSection('auto');
            setBottomLogEnabled(true, false);
            setBottomLogExpanded(true);
        }""")
        self.assertTrue(self.page.locator('#bottomLog .log-task').is_visible())
        self.assertIn("邮件领取", self.page.locator('#bottomLog').inner_text())
        self.assertNotIn("深渊", self.page.locator('#log').text_content())
        self.page.evaluate("""() => {
            for (let i=0;i<80;i++) logTo("second","消息 "+i);
            $('bottomLog').scrollTop = 50;
        }""")
        self.page.evaluate("""async () => {
            statusByAccount.second.step = "领取附件";
            await pollAutoLogs();
            logTo("second","下一条消息");
        }""")
        self.assertEqual(self.page.locator('#bottomLog').evaluate('el=>el.scrollTop'), 50)
        self.assertEqual(self.page.locator('#bottomLog .log-task').count(), 1)
        self.page.evaluate("switchAccount('first')")
        self.assertIn("下半场", self.page.locator('#bottomLog').inner_text())
        self.assertNotIn("邮件领取", self.page.locator('#bottomLog').inner_text())

    def test_long_steps_and_empty_polls_do_not_move_either_log(self):
        self.page.set_viewport_size({"width": 320, "height": 720})
        for view in ("log", "bottomLog"):
            with self.subTest(view=view):
                measurements = self.page.evaluate("""async id => {
                    if (id === 'log') showSection("logs");
                    else {
                        showSection("auto");
                        setBottomLogEnabled(true, false);
                        setBottomLogExpanded(true);
                    }
                    const el = $(id);
                    for (let i=0; i<60; ++i) logTo("first", "记录 "+i);
                    const run = taskLog.start("first","讨伐扫荡",30);
                    run.progress(9);
                    const marker = el.querySelector(".log-task-mark");
                    const measure = () => [el.scrollHeight, el.scrollTop, el.scrollWidth, marker.isConnected];
                    const results = [measure()];
                    const other = {name:"深渊重复战斗",stage:"第 1234/1500 场",
                        step:"等待战斗结算",elapsedMs:8123456,waiting:3};
                    statusByAccount.first = other;
                    await pollAutoLogs();
                    results.push(measure());
                    statusByAccount.first = null;
                    await pollAutoLogs();
                    run.progress(10);
                    results.push(measure());
                    el.scrollTop = 50;
                    statusByAccount.first = other;
                    await pollAutoLogs();
                    results.push(measure());
                    statusByAccount.first = null;
                    await pollAutoLogs();
                    results.push(measure());
                    run.finish();
                    results.push(measure());
                    return results;
                }""", view)
                self.assertEqual(measurements[0], measurements[1])
                self.assertEqual(measurements[1], measurements[2])
                self.assertGreater(measurements[0][1], 50)
                self.assertEqual(measurements[3], measurements[4])
                self.assertEqual([row[1] for row in measurements[3:]], [50, 50, 50])
                self.assertEqual([row[3] for row in measurements], [True] * 5 + [False])

    def test_diamond_motion_survives_polling_and_respects_reduced_motion(self):
        self.page.evaluate('showSection("logs"); pollAutoLogs()')
        for view in ("log", "bottomLog"):
            if view == "bottomLog":
                self.page.evaluate('showSection("auto"); setBottomLogEnabled(true, false); setBottomLogExpanded(true)')
            mark = self.page.locator(f"#{view} .log-task-mark")
            self.assertTrue(mark.is_visible())
            self.assertEqual(mark.get_attribute("aria-hidden"), "true")
            self.assertTrue(mark.evaluate("""async node => {
                const animations = node.getAnimations({subtree:true});
                if (animations.length !== 5 || !animations.every(a => a.effect.getTiming().duration === 2380))
                    return false;
                statusByAccount.first.elapsedMs += 1000;
                statusByAccount.first.step = "等待战斗结算";
                await pollAutoLogs();
                logTo("first", "收到任务消息");
                return node.isConnected && animations.every(a => node.getAnimations({subtree:true}).includes(a));
            }"""))
            self.page.emulate_media(reduced_motion="reduce")
            self.assertTrue(mark.evaluate("""node => !node.getAnimations({subtree:true}).length &&
                node.querySelectorAll('use').length === 4 && node.getBBox().width > 0"""))
            self.page.emulate_media(reduced_motion="no-preference")
        self.page.evaluate("statusByAccount.first = null; pollAutoLogs()")
        self.assertEqual(self.page.locator('.log-task-mark').count(), 0)

    def test_tail_fits_mobile_and_desktop_without_adding_a_log_entry(self):
        self.page.evaluate('showSection("logs"); pollAutoLogs()')
        for width in (320, 390, 1366):
            self.page.set_viewport_size({"width":width, "height":900})
            size = self.page.locator('#log .log-task-mark').evaluate('node => node.getBoundingClientRect().width')
            self.assertEqual(size, 9 if width == 320 else 11)
            self.assertTrue(self.page.locator('#log .log-task').evaluate(
                'node => node.clientHeight < 25 && node.scrollWidth <= node.clientWidth'))
            self.assertTrue(self.page.locator('#log').evaluate('node=>node.scrollWidth<=node.clientWidth'))
            self.assertFalse(self.page.evaluate('activeAcc().logHtml || logUnread'))
        self.page.evaluate("statusByAccount.first.step='<img src=x>'; pollAutoLogs()")
        self.assertEqual(self.page.locator('.log-task img').count(), 0)
        self.assertIn('<img src=x>', self.page.locator('#log').text_content())
