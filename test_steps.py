import hashlib
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import requests
from bs4 import BeautifulSoup

import yaml
from PIL import Image
import cards
import course
import main
import morning
import schedule_kyiv
import fuel
import steps
import transport


class Delivery(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name)
        for ctx in (patch.object(steps, "STATE", path), patch.object(steps, "CONTENT", path),
                    patch.dict(steps.os.environ, TELEGRAM_TOKEN="test"),
                    patch("transport.time.sleep")):
            ctx.start()
            self.addCleanup(ctx.stop)
        steps.save({"steps_state.json": {"next_step": 1}, "slots.json": {},
                    "photo_advices_state.json": {"published": []}}, False)
        self.now = datetime(2026, 12, 30, 11, 11, tzinfo=steps.KYIV)
        ctx = patch("transport.requests.request")
        self.request = ctx.start()
        self.addCleanup(ctx.stop)
        self.ok = Mock(status_code=200)
        self.ok.json.return_value = {"ok": True, "result": {"message_id": 321}}
        self.request.return_value = self.ok

    def add(self, stem, length):
        path = steps.CONTENT / stem
        path.parent.mkdir(exist_ok=True)
        path.with_suffix(".jpg").write_bytes(b"image")
        path.with_suffix(".txt").write_text("Title\n" + "a" * (length - 6), "utf8")

    def test_limit_and_repeat(self):
        self.add("steps/step_001", 1024)
        steps.publish("steps", self.now)
        steps.publish("steps", self.now)
        self.assertEqual(self.request.call_count, 1)
        self.assertEqual(len(self.request.call_args.kwargs["data"]["caption"]), 1024)
        self.assertEqual(steps.read("steps_state.json")["next_step"], 2)
        self.assertTrue((steps.CONTENT / "steps/step_001.jpg").exists())

    def test_long_retry(self):
        self.add("steps/step_001", 1025)
        self.request.side_effect = [requests.ConnectTimeout(), Mock(status_code=503),
                                    Mock(status_code=429, headers={"Retry-After":"5"}), self.ok, self.ok]
        steps.publish("steps", self.now)
        self.assertEqual(self.request.call_args_list[3].kwargs["data"]["caption"], "Title")
        self.assertEqual(self.request.call_args.kwargs["data"]["reply_to_message_id"], 321)
        self.assertEqual(len(self.request.call_args.kwargs["data"]["text"]), 1019)

    def test_ambiguous(self):
        self.add("steps/step_001", 1200)
        self.request.side_effect = [self.ok, requests.ReadTimeout()]
        with self.assertRaises(transport.DeliveryUnknown):
            steps.publish("steps", self.now)
        steps.publish("steps", self.now)
        with self.assertRaises(RuntimeError):
            steps.publish("steps", self.now + timedelta(days=1))
        self.assertEqual(self.request.call_count, 2)
        self.assertEqual(steps.read("slots.json")["2026-12-30:11:11"]["ids"], [321])

    def test_dynamic_course(self):
        steps.save({"steps_state.json":{"next_step":92}}, False)
        steps.publish("steps", self.now)
        self.request.assert_not_called()
        self.add("steps/step_092", 23)
        steps.publish("steps", self.now)
        self.assertEqual(steps.read("steps_state.json")["next_step"], 93)

    def test_original_photos(self):
        with patch.object(steps, "MEDIA", steps.CONTENT):
            folder = steps.CONTENT / "infographics"
            folder.mkdir()
            for name in ("10.jpg", "2.jpg"):
                Image.new("RGB", (60, 100), "green").save(folder / name)
            steps.publish("photo_advice", self.now, dry=True)
            self.request.assert_not_called()
            self.assertFalse(steps.read("slots.json"))
            for offset in range(3):
                steps.publish("photo_advice", self.now + timedelta(days=offset))
            self.assertEqual(self.request.call_count, 2)
            self.assertNotIn("caption", self.request.call_args.kwargs["data"])
            self.assertEqual(len(list(folder.iterdir())), 2)
            self.assertEqual(steps.read("photo_advices_state.json")["published"], ["2.jpg", "10.jpg"])

    def test_evening_cursor(self):
        steps.save({"evening_state.json": {}, "jokes_state.json": {}}, False)
        with patch("main.get_movie", return_value="🎬 " + "x"*1200):
            steps.publish("evening", self.now)
            steps.publish("evening", self.now)
        self.assertEqual(self.request.call_count, 3)
        parts = [c.kwargs["data"] for c in self.request.call_args_list]
        self.assertIn("superapp", parts[0]["caption"])
        self.assertIn("АНЕКДОТ", parts[1]["text"])
        self.assertIn("🎬", parts[2]["text"])
        self.assertTrue(all(x["disable_notification"] for x in parts[1:]))
        self.assertEqual(steps.read("jokes_state.json")["index"], 1)

    def test_checkpoint_paths(self):
        with patch("steps.subprocess.run") as git:
            steps.save({"slots.json":{}, "fuel_cache.json":{}}, True)
            args = [c.args[0] for c in git.call_args_list]
            self.assertEqual(args[0], ["git","add","--","state/slots.json","state/fuel_cache.json"])
            self.assertEqual(args[2][1:3], ["pull","--rebase"])
            self.assertEqual(args[3][1], "push")
            with self.assertRaises(ValueError):
                steps.save({"../content/file.json":{}}, True)


class Content(unittest.TestCase):
    def test_times(self):
        for month, utc_offset in [(1,2),(7,3)]:
            for mode,t in steps.TIMES.items():
                h,m = map(int,t.split(":"))
                when = datetime(2026, month, 5, h-utc_offset, m, tzinfo=timezone.utc)
                if mode == "afternoon":
                    when += timedelta(days=(2-when.weekday()) % 7)
                self.assertEqual(steps.scheduled(when),mode)
                for offset in (0, 5, 25, 45):
                    self.assertEqual(steps.scheduled(when + timedelta(minutes=offset), mode), mode)
                for offset in (-1, 46):
                    self.assertIsNone(steps.scheduled(when + timedelta(minutes=offset), mode))
        for day in [7,8]:
            self.assertEqual(steps.scheduled(datetime(2026,1,day,16,tzinfo=steps.KYIV)), "afternoon")

    def test_explicit_and_auto(self):
        monday = datetime(2026,12,28,16,tzinfo=steps.KYIV)
        self.assertIsNone(steps.scheduled(monday))
        self.assertEqual(schedule_kyiv.resolve(monday, mode="afternoon"), "afternoon")
        self.assertEqual(schedule_kyiv.resolve(monday, mode="morning"), "morning")
        with patch.dict(steps.os.environ, PUBLISH_ENABLED="false", GITHUB_ACTIONS="true"), \
             patch("sys.argv", ["main.py","--mode","morning","--persist-git"]), \
             patch("steps.publish") as send, patch("sys.stderr"):
            with self.assertRaises(SystemExit):
                steps.main()
            send.assert_not_called()

    def test_joke_queue(self):
        state = {}
        jokes = [steps.next_joke(state) for _ in range(798)]
        self.assertEqual(len(set(jokes)), 798)
        self.assertNotIn(None, jokes)
        self.assertIsNone(steps.next_joke(state))

    def test_morning_rotation(self):
        state = {}
        paths = [steps.media("morning", state) for _ in range(267)]
        self.assertEqual(len(set(paths[:266])), 266)
        self.assertEqual(paths[266], paths[0])

    def test_tmdb(self):
        movie = dict(title="A & B", release_date="2026-12-12", vote_average=7, overview="<тест>")
        with patch.object(main,"TMDB_API_KEY","test"), patch("main.http.get") as get:
            get.return_value.json.return_value = {"results":[movie]*6}
            self.assertEqual(main.get_cinema_premieres().count("A &amp; B"), 5)
            self.assertIn("&lt;тест&gt;",main.get_movie())

    def test_paragraphs(self):
        text = "x"*3000+"\n\n"+"y"*2200
        plan = transport.plan(text, "test.jpg")
        self.assertLessEqual(len(plan[0][1]["caption"]),1024)
        self.assertEqual([len(x["text"]) for _,x in plan[1:]], [3000,2200])
        self.assertEqual(list(map(len,transport.chunks("z"*8500))),[4096,4096,308])

    def test_all_posts(self):
        pool = json.loads((steps.CONTENT / "advices_text.json").read_text("utf8"))
        self.assertEqual(len(pool), 858)
        self.assertEqual(len({x["id"] for x in pool}), len(pool))
        self.assertEqual(len({x["source_hash"] for x in pool}), len(pool))
        for item in pool:
            self.assertTrue(item["text"].strip())
            self.assertNotIn("\ufffd", item["text"])
            self.assertEqual(hashlib.sha256(item["text"].encode()).hexdigest(),item["source_hash"])
        for path in (steps.CONTENT/"steps").glob("step_*.txt"):
            text=path.read_text("utf8").strip()
            actions=steps.delivery_plan("steps",course.caption(text),path.with_suffix(".jpg"),None)
            self.assertTrue(path.with_suffix(".jpg").is_file())
            self.assertLessEqual(len(transport.plain(actions[0][1]["caption"])),1024)
            self.assertEqual([m for m,_ in actions], ["sendPhoto"])
            self.assertEqual(actions[0][1]["caption"].count(text.splitlines()[0]),1)

    def test_calendar(self):
        for d in [datetime(2027,2,28), datetime(2028,2,28), datetime(2028,2,29)]:
            self.assertEqual("день рідкісних захворювань" in morning.data("Holiday", d),
                             (d + timedelta(days=1)).month == 3)

    def test_morning_all_days(self):
        from html import unescape
        rates = ("💰 КУРС ВАЛЮТ\n🇺🇦 НБУ: USD 45.23 | EUR 47.98\n"
                 "🏦 ПриватБанк: USD 45.20/45.66 | EUR 47.86/48.54\n"
                 "🐾 Монобанк: USD 45.21/45.65 | EUR 47.87/48.53\n₿ Bitcoin (BTC): 100 000.00 USDT")
        rows = {b+"|"+f: dict(price=100.99, updated_at="2027-12-31") for b in fuel.NETWORKS for f in fuel.FUELS}
        last = {k: dict(price=100) for k in rows}
        for i in range(366):
            d = (datetime(2028,1,1) + timedelta(days=i)).date()
            body, stage, _ = morning.format_post(d, rates, rows, last)
            self.assertLessEqual(len(transport.plain(body).encode("utf-16-le"))//2, 1024)
            self.assertEqual(body.count("100.99"), 12)
            self.assertIn("USDT\n\n<b>⛽", body)
            self.assertIn(morning.data("history", d), unescape(body))
            self.assertIn(morning.data("Holiday", d).split(", ")[0], unescape(body))
            self.assertIn("100 000.00 USDT", body)
            self.assertEqual(len(transport.plan(body, "test.jpg", html=True)), 1)
        self.assertTrue("▲" in fuel.block(rows, last))
        self.assertEqual(fuel.block({}, {}), "")

    def test_morning_fallback(self):
        d = datetime(2028,1,1,tzinfo=steps.KYIV)
        with patch("fuel.collect", side_effect=RuntimeError), patch("morning.bank",return_value="ok"), \
             patch("morning.bitcoin",return_value="BTC"):
            text, photo, markup, changes = steps.prepare("morning",d,False)
        self.assertIn("⛽",text)
        self.assertIn("BTC",text)
        self.assertIn("fuel_cache.json", changes)
        self.assertEqual(photo.parent.name, "morning")
        self.assertIn("Дізнатися",str(markup))

    def test_week(self):
        with patch("main.get_cinema_premieres", return_value="cinema"):
            for i in range(7):
                d = datetime(2026,12,28) + timedelta(days=i)
                post, image, _, state = steps.prepare("afternoon",d,True)
                if i == 2:
                    self.assertIn("КНИЖКОВА ПОЛИЦЯ",post)
                    self.assertEqual(image.parent.name,"books")
                elif i == 3:
                    self.assertEqual(post,"cinema")
                    self.assertEqual(image.parent.name,"cinema")
                else:
                    self.assertIn("advice_state.json",state)
                book, cover, markup, changes = steps.prepare("evening_book",d,True)
                self.assertEqual(cover.parent.name,"parables")
                self.assertIn("КНИГА НА ВЕЧІР",book)
                self.assertIn("boock1bot",str(markup))
                self.assertIn("wednesday_index" if i==2 else "index",changes["evening_book_state.json"])
        text,button = main.advice_post("A & B")
        self.assertIn("ПРОСТО ПРО СКЛАДНЕ:",text)
        self.assertIn("A &amp; B",text)
        self.assertIn("lifechaksdaybot",str(button))

    def test_single_evening(self):
        with patch("main.get_movie", return_value="🎬 Кіно"):
            parts = main.evening_parts(datetime(2026,12,31), "Жарт")
        [(method,payload)] = steps.delivery_plan("evening",parts,"x.jpg",None)
        self.assertEqual(method,"sendPhoto")
        body = payload["caption"]
        self.assertLess(body.index("superapp"),body.index("Жарт"))
        self.assertLess(body.index("Жарт"),body.index("🎬 Кіно"))

    def test_workflow(self):
        raw = (steps.ROOT/".github/workflows/daily.yml").read_text("utf8")
        wf = yaml.load(raw,Loader=yaml.BaseLoader)
        cfg = wf["on"]
        modes = cfg["workflow_dispatch"]["inputs"]
        self.assertEqual(modes["dry_run"]["default"],"true")
        self.assertEqual(modes["dry_run"]["options"],["true","false"])
        self.assertEqual(modes["mode"]["options"],["auto",*steps.TIMES])
        self.assertEqual(len(cfg["schedule"]),7)
        now = datetime(2026,12,31,15,45,tzinfo=steps.KYIV)
        for mode, trigger in zip(steps.TIMES, cfg["schedule"]):
            self.assertEqual(trigger["timezone"],"Europe/Kyiv")
            self.assertEqual(schedule_kyiv.resolve(now,trigger["cron"]),mode)
            self.assertEqual(schedule_kyiv.resolve(now,"",mode),mode)
        self.assertEqual(schedule_kyiv.resolve(now),"photo_advice")
        self.assertEqual(schedule_kyiv.resolve(now+timedelta(minutes=1)),"")
        self.assertIn("vars.PUBLISH_ENABLED == 'true'",raw)
        self.assertIn("inputs.dry_run == 'false'",raw)
        self.assertIn("git pull --rebase",raw)
        self.assertIn("needs.resolve.outputs.mode",wf["jobs"]["publish"]["concurrency"]["group"])
        self.assertNotIn("playwright",raw)

    def test_calendar_coverage(self):
        import main
        from html import escape
        dates = [datetime(2028,1,1) + timedelta(days=i) for i in range(366)]
        for name in ("history.txt", "Holiday", "Wiking"):
            lines = (steps.ROOT / name).read_text("utf8").splitlines()
            self.assertEqual([line[:5] for line in lines], [d.strftime("%m-%d") for d in dates])
            with patch("main.get_now") as clock:
                for d, line in zip(dates, lines):
                    clock.return_value = d
                    self.assertTrue(line[5] == " " and line[6:].strip())
                    value = main.get_data_by_date(Path(name).stem)
                    self.assertNotIn(value, ("", "Дані відсутні", "Помилка", "Файл не знайдено"))
                    self.assertIn(value, escape(line[6:]))

    def test_okko_products(self):
        products = [("95","pulls"),("95","euro"),("ДП","euro"),("ГАЗ",""),
                    ("ДП","pulls"),("100","pulls"),("AdBlue","")]
        body = json.dumps([dict(title=t, type=k, price=f"{70+i}.90",fuel_code=t)
                           for i,(t,k) in enumerate(products)])
        rows = {}
        fuel.parse_okko(body,rows,{},"2026-12-30")
        self.assertEqual([rows["ОККО|"+f]["price"] for f in fuel.FUELS],[70.9,71.9,72.9,73.9])
        self.assertTrue(all(q["raw_evidence"] in body for q in rows.values()))
        for label in ("100 PULLS","ДП PULLS","AdBlue"):
            self.assertIsNone(fuel.fuel_name(label))

    def test_fuel_evidence(self):
        q=dict(price=71.45,raw_evidence="ДП 71,45",source_url=fuel.OFFICIAL[1])
        self.assertTrue(fuel.verified(q,"WOG ДП 71,45"))
        self.assertFalse(fuel.verified(q,"ДП 70,45"))
        self.assertFalse(fuel.verified(q,"ДП 71,45",50))
        self.assertFalse(fuel.verified(dict(q,price=71.40),"ДП 71,45"))
        self.assertFalse(fuel.verified(dict(q,price=151,raw_evidence="151.00"),"151.00"))
        q["updated_at"] = "2027-01-01"
        with patch("fuel.collect",return_value={"WOG|ДП":q}):
            self.assertIn("WOG|ДП",fuel.prices(datetime(2027,1,1),{},False,{}))

    def test_cache_when_all_sources_fail(self):
        day = datetime(2028, 1, 1, tzinfo=steps.KYIV)
        cache = steps.read("fuel_cache.json")
        with patch.dict(fuel.os.environ, DEEPSEEK_API_KEY=""), \
             patch("transport.get", side_effect=RuntimeError("HTTP 403")):
            rows = fuel.prices(day, {}, False, cache)
        self.assertTrue(rows)
        self.assertEqual(set(rows), set(cache))
        block = fuel.block(rows, {}, day=day.date())
        for brand in fuel.NETWORKS:
            stamp = max(datetime.fromisoformat(v["updated_at"]).date()
                        for k,v in cache.items() if k.startswith(brand + "|"))
            self.assertIn(f"{brand.split('-')[0]} ({stamp:%d.%m})", block)
        with patch("fuel.collect", return_value={}):
            self.assertEqual(fuel.prices(day, {}, False, cache), rows)

    def test_cache_refresh(self):
        q = dict(price=71.45, raw_evidence="ДП 71,45", source_url=fuel.NEWS, updated_at="2027-01-02")
        cache = {}
        with patch("fuel.collect", return_value={"WOG|ДП":q}):
            fuel.prices(datetime(2027,1,3), {}, False, cache)
        self.assertEqual(cache, {"WOG|ДП":q})

    def test_html_and_viber(self):
        with patch("morning.data", return_value="A & B <C>"):
            text, _, _ = morning.format_post(datetime(2027,1,1), "test", {}, {})
        self.assertIn("A &amp; B &lt;C&gt;", text)
        self.assertNotIn("До Нового року", text)
        self.assertIn("A & B <C>", main.strip_html_for_viber(text))
        self.assertEqual(main.strip_html_for_viber("<b>Крок</b>\n<blockquote>ї &amp; є</blockquote>"),
                         "Крок\nї & є")
        html = "<b>" + "a"*1020 + "</b>"
        self.assertEqual(len(transport.plan(html, "x.jpg", html=True)), 1)

    def test_artwork(self):
        card = cards.advice_card(cards.GLYPHS)
        self.assertEqual(Image.open(card).size, (1200,675))
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/"sample.png"
            Image.new("RGB",(31,60),"red").save(path)
            original = path.read_bytes()
            im = Image.open(cards.infographic(path))
            self.assertEqual(im.size, (48,60))
            self.assertEqual(im.crop((8,0,39,60)).tobytes(), Image.open(path).tobytes())
            self.assertEqual(path.read_bytes(), original)
            Image.new("RGB",(48,60)).save(path)
            self.assertEqual(cards.infographic(path),path)

    def test_fuel_dates(self):
        soup=BeautifulSoup("<table><tr><th>Мережа А-95 ДП LPG</th></tr>"
                           "<tr><td>30.12.26 30.12.26 30.12.26</td></tr>"
                           "<tr><td>ОККО</td><td>77,90</td><td>-1</td><td>90,90</td>"
                           "<td>-1</td><td>56,90</td><td>0</td></tr></table>","html.parser")
        rows={}
        fuel.parse_table(soup,fuel.NEWS,datetime(2027,1,2),rows,{})
        self.assertFalse(rows)
        fuel.parse_table(soup,fuel.NEWS,datetime(2026,12,30),rows,{})
        self.assertEqual(rows["ОККО|Газ"]["price"],56.9)
