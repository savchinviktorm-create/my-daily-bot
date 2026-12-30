import hashlib
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import requests
from bs4 import BeautifulSoup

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
        self.assertEqual(len(self.request.call_args.kwargs["data"]["text"]), 1025)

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

    def test_photo_waves_and_preview(self):
        steps.publish("photo_advice", self.now)
        self.add("photo_advices/advice_002", 29)
        steps.publish("photo_advice", self.now, dry=True)
        self.request.assert_not_called()
        self.assertFalse(steps.read("slots.json"))
        steps.publish("photo_advice", self.now)
        steps.publish("photo_advice", self.now + timedelta(days=1))
        self.add("photo_advices/advice_001", 29)
        steps.publish("photo_advice", self.now + timedelta(days=2))
        self.assertEqual(self.request.call_count, 2)
        self.assertEqual(steps.read("photo_advices_state.json")["published"], [1,2])

    def test_checkpoint_paths(self):
        with patch("steps.subprocess.run") as git:
            steps.save({"slots.json":{}}, True)
            args = [c.args[0] for c in git.call_args_list]
            self.assertEqual(args[0], ["git","add","--","state/slots.json"])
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
                self.assertEqual(steps.scheduled(when),mode)
                for offset in (0, 5, 25, 45):
                    self.assertEqual(steps.scheduled(when + timedelta(minutes=offset), mode), mode)
                for offset in (-1, 46):
                    self.assertIsNone(steps.scheduled(when + timedelta(minutes=offset), mode))
        for day in [7,8]:
            self.assertIsNone(steps.scheduled(datetime(2026,1,day,16,tzinfo=steps.KYIV)))

    def test_paragraphs(self):
        text = "x"*3000+"\n\n"+"y"*2200
        plan = transport.plan(text, "test.jpg")
        self.assertLessEqual(len(plan[0][1]["caption"]),1024)
        self.assertEqual([len(x["text"]) for _,x in plan[1:]], [3000,2200])
        self.assertEqual(list(map(len,transport.chunks("z"*8500))),[4096,4096,308])

    def test_all_posts(self):
        pool = json.loads((steps.CONTENT / "advices_text.json").read_text("utf8"))
        self.assertTrue(pool)
        self.assertEqual(len({x["id"] for x in pool}), len(pool))
        self.assertEqual(len({x["source_hash"] for x in pool}), len(pool))
        for item in pool:
            self.assertTrue(item["text"].strip())
            self.assertNotIn("\ufffd", item["text"])
            self.assertEqual(hashlib.sha256(item["text"].encode()).hexdigest(),item["source_hash"])
        for path in (steps.CONTENT/"steps").glob("step_*.txt"):
            text=path.read_text("utf8").strip()
            actions=transport.plan(text,path.with_suffix(".jpg"))
            self.assertTrue(path.with_suffix(".jpg").is_file())
            self.assertLessEqual(len(actions[0][1]["caption"]),1024)
            self.assertEqual(actions[-1][1].get("text",actions[0][1]["caption"]),text)

    def test_calendar(self):
        import main
        with patch("main.get_currency_logic", return_value=""):
            for day in (datetime(2026,12,31,8,8), datetime(2027,1,1,8,8),
                        datetime(2027,2,1,8,8), datetime(2027,2,28,8,8),
                        datetime(2028,2,28,8,8), datetime(2028,2,29,8,8),
                        datetime(2027,4,30,8,8), datetime(2027,9,30,8,8)):
                with patch("main.get_now",return_value=day):
                    post = main.make_post(day)[0]
                    for file in ("history","Holiday","Wiking"):
                        value = main.get_data_by_date(file)
                        self.assertIn(value,post)
                        self.assertTrue(value)
                        self.assertNotIn(value, ("Дані відсутні", "Помилка", "Файл не знайдено"))
                    self.assertEqual("день рідкісних захворювань" in post,
                                     day.month == 2 and (day + timedelta(days=1)).month == 3)
                    self.assertIn("📜 <b>Цей день в історії:</b> "+main.get_data_by_date("Wiking"),post)
                    self.assertIn("└ "+main.get_data_by_date("history"),post)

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
        self.assertFalse(fuel.enough({"WOG|ДП":q,"WOG|Газ":q}))
        with patch("fuel.collect",return_value={"WOG|ДП":q}),patch("fuel.render") as render:
            self.assertIsNone(fuel.prepare(datetime.now(),{},False))
            render.assert_not_called()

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
