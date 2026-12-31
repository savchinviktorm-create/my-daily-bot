# my-daily-bot · @prostir_kor

Розклад у `.github/workflows/daily.yml` і вибір слота в `schedule_kyiv.py` використовують Europe/Kyiv. Python 3.12. Основний зовнішній сигнал — cron-job.org, резервний — GitHub Actions schedule. Затримка запуску, завантаження даних та збереження бронювання можуть змістити фактичну хвилину доставки.

| Київ | Рубрика | Джерело та черга |
|---|---|---|
| 08:08 | Ранок | 266 фото media/morning по колу, history.txt, Holiday, Wiking, банки, BTC/USDT та пальне в підписі |
| 11:11 | 91 крок | content/steps, steps_state.json, без видалення |
| 13:13 | Просто про складне | 858 порад content/advices_text.json, одна порада й кнопка |
| 15:00 | Практикум | 544 фото media/infographics без підпису, кожне один раз |
| 16:00 | Середа та четвер | Ср — media/books і загальний підпис. Чт — media/cinema та до п’яти TMDB now_playing для UA |
| 17:17 | Книга на вечір | books.txt, ілюстрації media/parables, кнопка книжкового застосунку |
| 20:20 | Вечір | Інтерактив, один із 798 жартів jokes.txt, TMDB popular і побажання. Ілюстрація media/evening |

Слоти щоденні, крім 16:00. Окремий явний запуск afternoon в інші дні викликає стару запасну пораду зі спільної черги. Початкового media/day у Git немає. Вечірній каталог із 768 рядків збігається з parables.txt після нормалізації переносів. На середу відведено окрему добірку художньої літератури з власним курсором. Денний слот не споживає books.txt. Назви на денних плакатах вбудовані в пікселі, тому нові плакати треба звіряти з добіркою вручну.

## Безпечна перевірка

З кореня проєкту в окремому середовищі Python 3.12 виконайте

```sh
python -m pip install -r requirements.txt
python -m unittest test_steps
python main.py --mode morning --dry-run
python main.py --mode steps --dry-run
python main.py --mode advice --dry-run
python main.py --mode photo_advice --dry-run
python main.py --mode afternoon --dry-run
python main.py --mode evening_book --dry-run
python main.py --mode evening --dry-run
```

Пробний запуск не надсилає повідомлень, не змінює state і не потребує токена Telegram. Ранок читає публічні API. Результати пробної перевірки 366 дат і докази цін зберігаються у tmp/calendar_lengths.csv та tmp/fuel_evidence.json. Прапорець --scheduled додає часову перевірку. Явний режим працює в будь-яку хвилину. auto шукає лише слот від планового часу до кінця 45-ї хвилини запізнення.

## Налаштування GitHub

1. Перевірте відкликання раніше оприлюднених ключів і створіть актуальні Repository secrets. TOKEN — токен Telegram, TMDB_API_KEY — актуальне кіно. DEEPSEEK_API_KEY і VIBER_TOKEN необов’язкові. За наявності VIBER_TOKEN вмикається дублювання ранку, текстової поради й вечора у Viber. Адресат Telegram зафіксований у transport.py. Файл .env.example є підказкою, автоматичного читання .env немає.
2. Дозвольте Actions записувати стан у main. Захист гілки має пропускати звичайні коміти github-actions[bot]. За потреби задайте змінну MINI_APP_URL. Тримайте Repository variable PUBLISH_ENABLED=false до готовності. Для бойового запуску встановіть рівно true.
3. Для перевірки в Run workflow оберіть конкретний режим та залиште dry_run=true. Старий запит тільки з ref приймається, але отримує auto і dry_run=true. GitHub підставляє однакові замовчування для UI й API. Старі завдання слід замінити.

## Сім завдань cron-job.org

Для кожного завдання вкажіть часовий пояс Europe/Kyiv і час за таблицею. Метод POST, URL

```text
https://api.github.com/repos/savchinviktorm-create/my-daily-bot/actions/workflows/daily.yml/dispatches
```

У розширених налаштуваннях додайте заголовки. Використовуйте окремий fine-grained PAT з доступом лише до цього репозиторію та Actions: write. Значення зберігайте тільки в налаштуваннях зовнішнього сервісу.

```http
Authorization: Bearer <PAT>
Accept: application/vnd.github+json
Content-Type: application/json
X-GitHub-Api-Version: 2026-03-10
```

| Час | Дні | JSON для бойового виклику |
|---|---|---|
| 08:08 | щодня | `{"ref":"main","inputs":{"mode":"morning","dry_run":"false"}}` |
| 11:11 | щодня | `{"ref":"main","inputs":{"mode":"steps","dry_run":"false"}}` |
| 13:13 | щодня | `{"ref":"main","inputs":{"mode":"advice","dry_run":"false"}}` |
| 15:00 | щодня | `{"ref":"main","inputs":{"mode":"photo_advice","dry_run":"false"}}` |
| 16:00 | ср, чт | `{"ref":"main","inputs":{"mode":"afternoon","dry_run":"false"}}` |
| 17:17 | щодня | `{"ref":"main","inputs":{"mode":"evening_book","dry_run":"false"}}` |
| 20:20 | щодня | `{"ref":"main","inputs":{"mode":"evening","dry_run":"false"}}` |

Під час перевірки замініть "false" на "true". Успішний HTTP-виклик означає приймання події GitHub. Результат доставки перевіряйте у вкладці Actions і в state/slots.json. Не використовуйте тест бойового запиту поза графіком.

[Створення завдань](https://docs.cron-job.org/creating-cron-jobs.html) · [GitHub dispatch](https://docs.github.com/en/rest/actions/workflows#create-a-workflow-dispatch-event) · [Розклад](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)

## Стан і відновлення

Обидва тригери використовують спільну групу concurrency за слотом із cancel-in-progress=false. Кожен запуск отримує поточну main, робить git pull --rebase і перевіряє YYYY-MM-DD:HH:MM у state/slots.json. Спочатку Actions записує reserved у Git, потім надсилає пост, фіксує отримані ID й завершує done разом із курсорами. Коміти обмежені конкретними state/*.json. Після синхронізації стану в хмарі регулярно підтягуйте коміти в GitHub Desktop.

За невизначеного результату перевірте канал, журнал і останні ID. Незавершене бронювання блокує цей слот до звірки. Якщо доставку підтверджено, узгодьте курсори й done. Видаляйте бронювання лише після підтвердження, що жодної частини не доставлено. Повторна відправка HTTP після збою не має гарантії exactly-once. Не запускайте незалежний другий публікатор. Файли медіа не видаляються. Для продовження вичерпаної черги фото додайте нові назви файлів, для жартів допишіть унікальні рядки в кінець.

## Джерела

НБУ звіряється за київською датою, Монобанк за часом котирувань. Для ПриватБанку та BTC контролюється дата HTTP-відповіді. Окремої мітки останньої угоди ці відповіді не містять. Для BTC/USDT доступні Binance, Binance Vision і Bybit.

Пальне завантажується через HTTP із джерел ОККО, WOG, БРСМ і датованих таблиць enkorr. Додаткова перевірка DeepSeek допускає лише підтвердження цін із вихідного матеріалу. За відсутності двох мереж блок пропускається. Зміни відносно fuel_last.json показуються за наявності місця. Використовується sendPhoto, без залежності від вебпрев’ю. Спочатку скорочуються декоративні символи, далі підказки, за потреби історичний текст. Крайній резерв — відповідь із повним текстом та кнопкою.

Коли TMDB недоступний, запасні фільми не позначаються прем’єрами й не мають вигаданих рейтингів. Джерела описів — Держкіно України. [Мої думки тихі](https://www.usfa.gov.ua/movie-catalog/moi-dumky-tykhi-i14148), [Люксембург, Люксембург](https://usfa.gov.ua/press-center/film-lyuksemburg-lyuksemburg-stane-vidkryttyam-spring-edition-u-sarayevo-belgradi-gerceg-novi-i13674), [Лісова пісня. Мавка](https://usfa.gov.ua/films/lisova-pisnya-mavka/).
