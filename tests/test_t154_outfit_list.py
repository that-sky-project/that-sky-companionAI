"""完整装扮清单：全部 / 按分类，一件不漏；原来的简要列表不变。只用假数据。"""
import importlib
import os
from contextlib import ExitStack
from pathlib import Path
import re
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
APP, BOT = ROOT / "app", ROOT / "app/bot"


class FakeEngine:
    bad = ()
    def check(self, text, _groups):
        return [w for w in self.bad if w in text]


class Case(unittest.TestCase):
    def setUp(self):
        scope = ExitStack(); self.addCleanup(scope.close); ctx = scope.enter_context
        data = Path(ctx(tempfile.TemporaryDirectory(prefix="t154-", dir=ROOT / "tests")))
        ctx(patch.dict(os.environ, XG_DATA_DIR=str(data), OWNER_UUID="owner"))
        ctx(patch.dict(sys.modules))
        ctx(patch.object(sys, "path", [str(BOT), str(APP), str(APP / "src"), str(APP / "escort-v31-server"), *sys.path]))
        for name in ("ai_companion", "wardrobe"):
            sys.modules.pop(name, None)
        paths = importlib.import_module("xg_paths")
        ctx(patch.object(paths, "DATA", data))
        ctx(patch.object(paths, "name_table", side_effect=lambda filename: data / filename))
        self.ai = importlib.import_module("ai_companion")
        self.w = self.ai.wardrobe_mod
        keys = ([f"CharSkyKid_Mask_M{i}" for i in range(40)] + [f"CharSkyKid_Hair_H{i}" for i in range(30)]
                + ["CharSkyKid_Wing_W1", "CharSkyKid_Horn_E1", "CharSkyKid_Hat_F1", "CharSkyKid_Face_G1", "CharSkyKid_Tail_T1", "CharSkyKid_Prop_None",
                   "CharSkyKid_Prop_A", "CharSkyKid_Prop_B", "emote_upgrade_bird_01"])
        self.names = {str(self.w.fnv1a32(k)): {"key": k, "name": {"Mask": "面具", "Hair": "发型"}.get(k.split("_")[1], "物品") + k.split("_")[2]}
                      for k in keys if k.startswith("Char") and "None" not in k}
        for k in ("CharSkyKid_Prop_A", "CharSkyKid_Prop_B"):
            self.names[str(self.w.fnv1a32(k))]["name"] = "奖杯"
        self.reply = {"unlocks": [{"name": k} for k in keys]}
        client = SimpleNamespace(post=lambda path, _b: self.reply if path == self.w.P_UNLOCKS else
                                 {"set_outfit": {"mask": {"id": self.w.fnv1a32("CharSkyKid_Mask_M3")}}})
        self.box = self.w.Wardrobe(client, root=data, control_dir=data / "control")
        self.box._names = self.names
        self.engine = FakeEngine()
        ctx(patch.object(self.ai.textcheck, "engine", lambda: self.engine))
        ctx(patch.object(self.ai, "log", lambda *a, **k: None))
        c = self.c = object.__new__(self.ai.Companion)
        c.lock = threading.RLock(); c.sent = []; c.fail = {}
        c._wardrobe = lambda: self.box
        def send(text, ch="local", *, recipient=None, remember=True):
            if c.fail.get(text[:3], 0):
                c.fail[text[:3]] -= 1
                return {"status": "failed"}
            c.sent.append(text); return {"status": "submitted"}
        c.send = send
        class Stop(threading.Event):                      # 测试不真等
            def wait(self, timeout=None): return self.is_set()
        self.Stop = Stop

    def run_list(self, slots):
        self.c._send_outfit_listing({"sender": "u", "stop": self.Stop()}, "u", "local", slots)
        return self.c.sent

    def test_phrases(self):
        p = self.w.parse_full_list
        every = [k for k, _ in self.w.FULL_SLOTS]
        for text in ("列出所有装扮", "把你已拥有的全部装扮都发出来", "小光列出你所有的衣服", "给我列出全部装扮，一个不漏",
                     "你所有的装扮发给我看看", "列出你拥有的所有装扮"):
            self.assertEqual(p(text), every, text)
        for text, slots in (("你有哪些面具", ["mask"]), ("你拥有哪些面具？", ["mask"]), ("列出全部发型", ["hair"]),
                            ("面具有哪些", ["mask"]), ("把你的发型都发给我", ["hair"]), ("你现在拥有什么斗篷呀", ["wing"]),
                            ("告诉我你有哪些面具和发型", ["hair", "mask"]), ("你有多少背饰", ["prop"]),
                            ("所有面具", ["mask"]), ("你有哪些能穿的裤子", ["body"]), ("列一下头饰", ["hat"])):
            self.assertEqual(p(text), slots, text)
        for slot, label in self.w.FULL_SLOTS:          # 每个部位都能单独问，不只面具和发型
            for text in (f"你有哪些{label}", f"列出全部{label}", f"把你的{label}都发给我"):
                self.assertEqual(p(text), [slot], text)
        self.assertEqual([label for _, label in self.w.FULL_SLOTS],
                         ["发型", "斗篷", "裤子", "颈部", "面具", "发饰", "背饰", "鞋子", "面饰", "尾饰"])
        for text in ("你有哪些腿", "你有多少光翼", "你有哪些衣服", "你都有什么装扮", "换成双马尾", "脱掉面具", "换个面具", "斗篷换经典白斗篷", "我有哪些面具",
                     "你戴的什么面具", "你喜欢什么发型", "他有哪些斗篷", "你没有什么面具", "你的面具是什么", "面具", "这个斗篷多少钱",
                     "全部的人都来了", "所有人都有斗篷吗我看看", "你有哪些叫声", "你有什么魔法"):
            self.assertIsNone(p(text), text)
        self.assertEqual(self.ai.parse_outfit_command("你有哪些衣服"), "list")

    def set_trigger(self, doc):
        path = self.ai.ROOT / "control/chat_trigger.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.ai.json.dumps(doc, ensure_ascii=False), encoding="utf-8")

    def test_any_prefix_or_none(self):
        def said(msg):
            hit = self.ai.trigger_match(msg)
            return hit.group(1) if hit else None
        self.assertEqual((said("/你好"), said("／你好"), said("你好")), ("你好", "你好", None))
        for prefix in ("小光", "!", "@", "✨", "小光，"):
            self.set_trigger({"mode": "prefix", "prefix": prefix})
            self.assertEqual(said(prefix + " 带我去霞谷"), "带我去霞谷", prefix)
            self.assertIsNone(said("带我去霞谷")); self.assertIsNone(said("/带我去霞谷"))
        self.set_trigger({"mode": "prefix", "prefix": "小光"})
        self.assertEqual(said("小光，你有哪些斗篷"), "你有哪些斗篷")
        self.set_trigger({"mode": "all", "prefix": "小光"})
        for msg in ("你有哪些斗篷", "/你有哪些斗篷", "小光，你有哪些斗篷"):
            self.assertEqual(said(msg), "你有哪些斗篷", msg)

    def test_travel_and_candle_commands_follow_the_prefix(self):
        import time
        ai, c, seen, candle = self.ai, self.c, [], []
        c.account, c.echoes, c.dry_run = {"user_uuid": "me"}, [], True
        c.client = SimpleNamespace(level_id=""); c.name_of = lambda _u: "x"
        c.memory = SimpleNamespace(add_line=lambda *a, **k: 1); c._remember_chat_context = lambda *a, **k: None
        c.can_see = lambda *_a: True
        class Done(Exception): pass
        patcher = patch.object(ai.Companion, "map_id", 1); patcher.start(); self.addCleanup(patcher.stop)
        def ingress(_b, _s, raw, *_a): seen.append(raw); raise Done
        def on_candle(_b, _s, raw, _ch): candle.append(raw); return False
        with patch.object(ai.travel_chat_v25, "capture_ingress", ingress), patch.object(ai, "_owner_candle_command", on_candle), \
                patch.object(ai.minigame_chat, "handle", lambda *a, **k: False):
            for doc, msg in (({"mode": "prefix", "prefix": "/"}, "／带我去霞谷"), ({"mode": "prefix", "prefix": "小光"}, "小光，带我去霞谷"),
                             ({"mode": "all", "prefix": "/"}, "带我去霞谷")):
                self.set_trigger(doc)
                with self.assertRaises(Done): c.on_chat("u", msg, "local")
        self.assertEqual(seen, ["/带我去霞谷"] * 3); self.assertEqual(candle, seen)
        for raw in seen:
            self.assertIsNotNone(ai.travel_chat_v25.parse(raw))

    def test_hints_follow_the_prefix(self):
        import wander
        lines = ["回“/备注+名字”就好～", "60秒内回/好", "可以吗？回/好", "想和我拥抱，回/同意或/拒绝", "发“/带我去雨林”我就带你过去。",
                 "（/停下 等你拿，/继续跑 接着走，/跳过 换下一张，/停止巡游 结束）", "说“/列出全部装扮”就全发"]
        for x in lines: self.assertEqual(self.ai.localize_hints(x), x)
        self.set_trigger({"mode": "prefix", "prefix": "@"})
        for x in lines: self.assertEqual(self.ai.localize_hints(x), x.replace("/", "@"))
        self.assertIn("“@”", self.ai.trigger_note())
        self.set_trigger({"mode": "all", "prefix": "/"})
        for x in lines: self.assertEqual(self.ai.localize_hints(x), x.replace("/", ""))
        self.assertEqual(self.ai.localize_hints("你/我都行 1/2 /好看"), "你/我都行 1/2 /好看")
        self.assertNotIn("/", wander.sit_line("", ("all", "/"))); self.assertIn("“小光你好”", wander.sit_line("", ("prefix", "小光")))
        self.assertEqual(wander.sit_line("", ("prefix", "/")), wander.SIT_HINT)
        self.assertEqual(self.ai.Companion.trigger_setting(), ("all", "/"))

    def test_everything_is_sent_once(self):
        sent = self.run_list([k for k, _ in self.w.FULL_SLOTS])
        text = "、".join(re.sub(r"^.*?：", "", s) for s in sent)
        got = [re.sub(r"（穿着）$", "", x) for x in text.split("、")]
        for row in self.names.values():
            if row["name"] != "奖杯":
                self.assertEqual(got.count(row["name"]), 1, row["name"])
        self.assertIn("奖杯×2", got)
        self.assertIn("面具（40件）：", "".join(sent)); self.assertIn("尾饰（1件）", "".join(sent))
        self.assertIn("发饰（2件）", "".join(sent)); self.assertNotIn("头饰", "".join(sent))
        self.assertIn("面具M3（穿着）", "".join(sent))
        self.assertTrue(all(len(s) <= 60 for s in sent)); self.assertEqual(sent[-1], "发完啦，都在上面了")

    def test_category_only(self):
        sent = self.run_list(["mask"])
        self.assertTrue(all(s.startswith("面具") for s in sent[:-1]))
        self.assertEqual(self.run_list(["feet"])[-2], "鞋子：还没有呢")

    def test_brief_list_unchanged(self):
        lines = self.box.list_lines()
        self.assertEqual(len(lines), 2) if len(lines) < 3 else self.assertEqual(len(lines), 3)
        self.assertTrue(all(len(x) <= 48 for x in lines))

    def test_unreadable_list_is_not_called_complete(self):
        for reply in ({"error": "x"}, {}, {"unlocks": [{"name": "CharSkyKid_Mask_M1"}], "status": "failed"}):
            self.reply = reply; self.c.sent.clear()
            self.assertEqual(self.run_list(["mask"]), ["装扮清单没读出来，等会儿再问我一次"])

    def test_filtered_name_does_not_lose_neighbours(self):
        self.engine.bad = ("面具M7", "M8、面具M9")            # 单个被拦；两个连在一起才被拦
        with patch.object(self.box, "full_list", return_value=[("面具", ["面具M6", "面具M7", "面具M8", "面具M9"], 4)]):
            sent = self.run_list(["mask"])
        for name in ("面具M6", "面具M8", "面具M9"):
            self.assertIn(name, "".join(sent))
        self.assertFalse(any(self.engine.check(s, ()) for s in sent[:-1]))
        self.assertIn("有1件的名字会被聊天屏蔽", sent[-1])

    def test_retry_then_report(self):
        self.c.fail = {"面具（": 2}
        self.assertEqual(self.run_list(["mask"])[-1], "发完啦，都在上面了")
        self.c.sent.clear(); self.c.fail = {"面具（": 9}
        self.assertIn("有1条没发出去", self.run_list(["mask"])[-1])

    def test_one_at_a_time_and_stop(self):
        started = []
        with patch.object(self.c, "_send_outfit_listing", side_effect=lambda job, *a: started.append(job)):
            self.assertTrue(self.c.start_outfit_listing("u", "local", ["mask"]))
            self.assertFalse(self.c.start_outfit_listing("other", "local", ["mask"]))
            self.assertFalse(self.c.stop_outfit_listing("other"))
            self.assertTrue(self.c.start_outfit_listing("u", "local", ["hair"]))
            self.assertTrue(self.c.handle_outfit_command("u", "别发了", "local", True))
        self.assertTrue(self.c._outfit_listing["stop"].is_set()); self.assertEqual(self.c.sent, ["好，不发啦"])

    def test_tool_and_visibility(self):
        with patch.object(self.c, "start_outfit_listing", return_value=True) as start:
            turn = {"sender": "u", "ch": "local", "lines": []}
            self.assertTrue(self.c.tool_list_outfits(turn, scope="category", categories=["面具"])["ok"])
            self.assertEqual(start.call_args.args[2], ["mask"])
            self.assertFalse(self.c.tool_list_outfits(turn, scope="category", categories=["车"])["ok"])
            start.reset_mock(); self.assertTrue(self.c.tool_list_outfits(turn)["ok"]); start.assert_not_called()
            self.assertTrue(turn["lines"])
            self.assertTrue(self.c.handle_outfit_command("u", "你有哪些面具", "local", False)); start.assert_not_called()


if __name__ == "__main__":
    unittest.main()
