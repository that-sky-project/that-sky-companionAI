"""T173：只跑实际聊天代码和离线数据；不构造账号、网络客户端或后台线程。"""
from contextlib import ExitStack
import importlib
import os
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
BOT = APP / "bot"


class ChatTest(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        ctx = stack.enter_context
        data = Path(ctx(tempfile.TemporaryDirectory(prefix="t173-chat-", dir=ROOT / "tests")))
        ctx(patch.dict(os.environ, XG_DATA_DIR=str(data), OWNER_UUID="owner"))
        ctx(patch.object(sys, "path", [str(BOT), str(APP), str(APP / "src"),
                                      str(APP / "escort-v31-server"), *sys.path]))
        no_api = Mock(side_effect=AssertionError("offline tests only"))
        ctx(patch.dict(sys.modules, {"qfsky.skyapi": NS(SkyApiError=Exception, SkyClient=no_api,
                                                       cn_user_agent=no_api), "ai_secrets": NS()}))
        for name in ("ai_companion", "wardrobe", "game_context", "chat_output"):
            sys.modules.pop(name, None)
        paths = importlib.import_module("xg_paths")
        ctx(patch.object(paths, "DATA", data))
        ctx(patch.object(paths, "name_table", side_effect=lambda filename: data / filename))
        ai = self.ai = importlib.import_module("ai_companion")
        self.w = ai.wardrobe_mod
        ctx(patch.object(ai, "log"))
        ctx(patch.object(ai, "_pose_state", return_value={}))
        ctx(patch.object(ai, "situation", return_value=""))
        ctx(patch.object(ai.personas, "active", return_value={"prompt": "测试"}))
        ctx(patch.object(ai, "OWNER", "owner"))
        ctx(patch.object(ai.time, "sleep", side_effect=AssertionError("no waits")))
        bot = self.bot = object.__new__(ai.Companion)
        bot.lock, bot.send_lock = threading.RLock(), threading.Lock()
        bot.account, bot.names = {"user_uuid": "bot"}, {}
        bot.last_reply, bot.global_last = {}, -10.0
        bot.name_of = lambda _: "朋友"
        bot.client = Mock()
        bot.reply_local = threading.local()
        bot.llm = NS(configured=False, chat=Mock(side_effect=AssertionError("no model")))
        bot.web = NS(begin_turn=lambda _: {"allowed": False})
        bot._speaker_memory = lambda _: ""
        bot._chat_context_history = lambda *a, **k: []
        bot.dry_run = True
        ctx(patch.object(ai.Companion, "map_id", 1))
        ctx(patch.object(ai.social_commands, "semantic_candidate", return_value=False))
        ctx(patch.object(ai.travel_chat_v25, "route_pending", return_value=NS(handled=False, remaining=None)))
        self.data = data

    def test_phrases(self):
        parse = self.w.parse_full_list
        every = [s for s, _ in self.w.FULL_SLOTS]
        for text in ("我想看看你全部的装扮", "把你能换的所有衣服发我看看", "给我一份完整的穿搭清单",
                     "麻烦把你的装扮全列出来", "你有哪些衣服，全部列给我", "请展示你所有的服装"):
            self.assertEqual(parse(text), every, text)
        for text in ("别列出全部装扮", "所有人都穿衣服", "你为什么发全部装扮", "你有全部装扮吗",
                     "坐下", "你有多少装扮全部加起来", "装扮清单有问题", "你所有的衣服都发光了",
                     "如果我说“列出所有装扮”", "你都有什么装扮", "换掉所有衣服", "你没有什么面具"):
            self.assertIsNone(parse(text), text)

    def test_no_tool_expansion_or_invented_consent(self):
        bot = self.bot
        bot.start_outfit_listing = Mock(return_value=True)
        turn = {"sender": "u", "ch": "local", "lines": []}
        labels = [label for _, label in self.w.FULL_SLOTS]
        self.assertFalse(bot.tool_list_outfits(turn, scope="all")["ok"])
        self.assertFalse(bot.tool_list_outfits(turn, scope="category", categories=labels)["ok"])
        self.assertFalse(bot.run_tool("list_outfits", '{"scope":"category","categories":["面具"]}', turn)["ok"])
        for said in ("坐下", "你有哪些衣服", "你有哪些面具", "别再列出所有装扮"):
            turn["said"] = said
            self.assertFalse(bot.run_tool("list_outfits", '{"scope":"all"}', turn)["ok"])
        turn["said"] = "你有哪些面具"
        self.assertFalse(bot.tool_list_outfits(turn, scope="category", categories=["斗篷"])["ok"])
        bot.start_outfit_listing.assert_not_called()
        self.assertTrue(bot.tool_list_outfits(turn, scope="category", categories=["面具"])["ok"])
        turn["said"] = "列出所有装扮"
        self.assertTrue(bot.run_tool("list_outfits", '{"scope":"all"}', turn)["ok"])
        self.assertEqual(bot.start_outfit_listing.call_count, 2)

    def test_duplicate_direct_and_tool_share_cooldown(self):
        bot = self.bot
        with patch.object(self.ai.threading, "Thread") as thread, patch.object(self.ai.time, "monotonic") as now:
            now.return_value = 100
            bot.send = Mock()
            bot.handle_outfit_command("u", "列出全部装扮", "local", True)
            bot.handle_outfit_command("u", "列出所有装扮", "local", True)
            bot._outfit_listing["stop"].set()
            turn = {"sender": "u", "ch": "local", "said": "列出所有装扮", "lines": []}
            self.assertFalse(bot.tool_list_outfits(turn, scope="all")["ok"])
            thread.assert_called_once()
            bot.send.assert_not_called()
            now.return_value += 46
            self.assertTrue(bot.tool_list_outfits(turn, scope="all")["ok"])
            self.assertEqual(thread.call_count, 2)

    def test_visible_text_and_stream_boundaries(self):
        visible = self.ai.visible_text
        for text in ("OK!", "Sky is fun 123", "7.33", "我有 132 个", "Not found", "timeout",
                     "https://example.com/a_b?x=2", "Day 1 / 2", "I think it's 42", "12:34"):
            self.assertEqual(visible(text), text)
        self.assertTrue(self.ai.BANNED.search(visible("https://example.com/a_b")))
        for text in ("T_T", "好难过T_T", "Q_Q 别走嘛", "o_O", "x_x", "=_=", ">_<", "(´･ω･`)", "ヾ(≧O≦)〃嗷~",
                     "{哈哈}", "</3", "哥哥[爱心]", "(。・ω・。)"):      # 人设鼓励用颜文字，不能整句吞掉
            self.assertEqual(visible(text), text)
        markers = ("{scope: all}", "`sit`", "<tool_call>\n参数</tool_call>", "<｜DSML｜function_calls>参数</｜DSML｜function_calls>",
                   "<function_calls>\n参数\n</function_calls>", "[动作：挥手]", "【 动 作：挥手 】",
                   "[站姿:xxx]", "（动作: 坐下）", "<think>内部推理</think>", "list_outfits",
                   "CharSkyKid_Hair_Ab", "tool_xyz", "listOutfits(scope=all)", "sit()", "ERR-42",
                   "seat_prop_changed", "E_INVALID_REQUEST", "detail: 失败了", "识别结果：失败",
                   '["参数"]', '[1]', '{"scope":"all"}', '"arguments":', "scope=all", "面具：#123",
                   "\x60\x60\x60python\nprint('内容')\n\x60\x60\x60", "内部原因：没有权限")
        for text in markers:
            self.assertEqual(visible(text), "", text)
            self.assertFalse(self.bot.format_reply(text), text)
        self.assertEqual(visible("嗨<think>\n不发这段\n</think>呀"), "嗨呀")
        self.assertEqual(visible(iter(["<thi", "nk>秘密", "</thi", "nk>"])), "")
        self.assertEqual(visible(["<tool", "_call>", "坐下", "</tool_call>"]), "")
        self.assertEqual(self.bot.format_reply([{"type": "text", "text": "你好"},
                                                {"type": "thinking", "text": "秘密"}]), ["你好"])
        self.assertFalse(self.bot._safe_batch(["<think>", "秘密", "</think>"]))

    def test_final_transport_after_rewrite_and_direct_relay(self):
        bot = self.bot
        bot.pass_review = Mock(return_value="识别结果：seat_taken")
        self.assertEqual(bot.send("没坐上")["status"], "blocked")
        self.assertEqual(bot.send("tool_read()")["status"], "blocked")
        self.assertFalse(bot._post_game_chat("list_outfits()", "local", 1, once=True)[0])
        bot.client.post.assert_not_called()
        bot.client._post_once.assert_not_called()
        bot.pass_review.return_value = "Hello 23"
        self.assertEqual(bot.send("Hello 23")["text"], "Hello 23")

    def test_shorten_does_not_reintroduce_code(self):
        self.bot.reply_local.context = {"system": "测试"}
        self.bot.llm = NS(configured=True, chat=Mock(return_value={"content": '<tool_call>不要发</tool_call>'}))
        self.assertEqual(self.bot.format_reply("很长" * 45), [])

    def test_body_tools_are_not_actions_or_replies(self):
        bot = self.bot
        bot.send, bot.emote, bot.run_tool = Mock(), Mock(), Mock()
        bot.llm = NS(configured=True, chat=Mock(return_value={"content": [
            "<think>[动作:跟着走]</think>", '<tool_call>{"name":"list_outfits"}</tool_call>']}))
        bot.pending = {("owner", "local"): [{"text": "你好"}]}
        bot._respond_locked("owner", "local")
        bot.emote.assert_not_called()
        bot.run_tool.assert_not_called()
        bot.send.assert_not_called()

    def test_real_tool_must_not_join_separate_lines_into_request(self):
        bot = self.bot
        bot.send, bot.start_outfit_listing = Mock(), Mock()
        call = {"function": {"name": "list_outfits", "arguments": '{"scope":"all"}'}, "id": "1"}
        bot.llm = NS(configured=True, chat=Mock(side_effect=[{"tool_calls": [call]}, {"content": "嗯"}]))
        bot.pending = {("owner", "local"): [{"text": "列出所有"}, {"text": "装扮"}]}
        bot._respond_locked("owner", "local")
        bot.start_outfit_listing.assert_not_called()
        self.assertIn("没有明确要求", bot.llm.chat.call_args.args[0][-1]["content"])

    def test_no_raw_names_or_ids(self):
        w = self.w
        keys = ["CharSkyKid_Hair_S01SomeName", "CharSkyKid_Hair_B", "CharSkyKid_Hair_C"]
        box = w.Wardrobe(NS(post=lambda *a: {"unlocks": [{"name": k} for k in keys],
                                            "set_outfit": {"hair": {"id": w.fnv1a32(keys[0])}}}),
                         root=self.data, control_dir=self.data / "control")
        box._names = {str(w.fnv1a32(keys[1])): {"name": "Some Name"},
                      str(w.fnv1a32(keys[2])): {"name": "短发"}}
        self.assertEqual(box.full_list(["hair"]), [("发型", ["短发", "还有 2 件没有中文名"], 3)])
        self.assertIn("还有 2 件没有中文名", "".join(box.list_lines()))
        groups = [("发型", ["还有 2 件没有中文名"], 2), ("鞋子", ["还有 3 件没有中文名"], 3)]
        self.assertEqual(self.bot._outfit_messages(groups), (["还有 5 件没有中文名"], 0))
        for message in (*box.show_lines(), box.plan_change("换成SomeName")["message"],
                        self.ai.outfit_text({"parts": [{"label": "发型", "name": keys[0], "id": 123}]})):
            self.assertNotRegex(message, "Some|CharSkyKid|#|123")
        lines = self.ai.game_context.reply_lines({"ok": True, "outfit": [
            {"name": "CharSkyKid_Test", "label": "发型", "field_id": 123, "tint_codes": (1, 2)},
            {"name": "短裤", "label": "裤子", "field_id": 42, "tint_codes": (1, 2)}]})
        self.assertIn("短裤", "".join(lines))
        self.assertNotRegex("".join(lines), "CharSkyKid|ID|123|染色码|1/2")

    def test_one_seat_result_and_no_automatic_retry(self):
        ai, bot = self.ai, self.bot
        bot.send, bot.control, bot._start_sit_watch = Mock(), Mock(), Mock()
        bot.pending = {("owner", "local"): ["坐下"]}
        with patch.object(ai, "_minigame_blocks_action", return_value=False):
            bot._respond_locked("owner", "local")
        bot.send.assert_not_called()
        ai._pose_state.return_value = {"sit_failed": {"reason": "no_seat", "at": 11,
                                                      "detail": "T137_hidden_test"}}
        self.assertEqual(bot._watch_sit_result("owner", "local", 11), "sit_failed")
        bot.send.assert_called_once()
        self.assertIn("先坐", bot.send.call_args.args[0])
        self.assertNotIn("T137", bot.send.call_args.args[0])
        bot.move("sit", "owner")
        bot.control.assert_called_once()
        bot._start_sit_watch.assert_called_once()

    def test_sit_timeout_only_one_message(self):
        self.bot.send = Mock()
        self.assertEqual(self.bot._watch_sit_result("owner", "local", 0, timeout=0), "timeout")
        self.bot.send.assert_called_once()
        self.assertLessEqual(len(self.bot.send.call_args.args[0]), 32)


if __name__ == "__main__":
    unittest.main()
