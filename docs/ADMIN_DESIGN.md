# SEABLUU Admin — дизайн-система

Палитра взята с аватарок Telegram-каналов: глубокий океан (логотип SEA BLUU), прозрачная голубая медуза,
розовый румянец, жёлтые звёздочки. Шрифт — Nunito (округлый, дружелюбный). Светлая и тёмная темы.

## Сборка CSS

Tailwind 3 собирается в `app/static/css/app.css` (файл коммитится, Docker ничего не собирает):

```
npm install
npm run build:css     # после правки шаблонов или app.src.css
npm run watch:css     # во время разработки
```

Если в шаблоне появился новый класс Tailwind, а CSS не пересобран — класс не сработает.

## Файлы

| Файл | Что внутри |
| --- | --- |
| `app/static/css/app.src.css` | токены цветов (CSS-переменные), компоненты `.btn`, `.card`, `.input`, … |
| `tailwind.config.js` | Tailwind-цвета ссылаются на переменные → темы переключаются сами |
| `app/static/js/app.js` | `api()`, `toast()`, `confirmAction()`, `can()`, форматтеры, `stageInfo()` / `stageBadge()` |
| `app/templates/base.html` | каркас: сайдбар, топбар, мобильная навигация, тосты, диалог подтверждения |
| `app/templates/orders.html` | эталонная страница: фильтры, таблица + мобильные карточки, пагинация, массовые действия, выезжающая панель |
| `app/templates/dashboard.html` | эталон карточек/метрик |

## Цвета (только семантические классы, без `gray-*`, `white/10` и т.п.)

- Фон/поверхности: `bg-bg`, `bg-surface`, `bg-surface-2`, `bg-surface-3`
- Текст: `text-ink` (основной), `text-ink-2` (вторичный), `text-ink-3` (подписи)
- Линии: `border-line`
- Акцент: `bg-primary`/`text-primary`, `bg-primary-soft`, шкала `ocean-50…900`
- Настроение: `aqua` (медуза), `blush` (розовый), `star` (жёлтый), `mint` (успех), `danger`.
  У каждого есть `-soft` (фон) и `-ink` (текст на этом фоне): `bg-blush-soft text-blush-ink`.

Не используйте `text-white` на обычных поверхностях — только на `bg-primary`/градиентах океана.

## Компоненты

- Страница: `.page-header` → `.page-title` + `.page-subtitle`, справа кнопки.
- Карточка: `.card` (+ `.card-pad` или `.card-header` с `.card-title`).
- Метрика: `.stat`, `.stat-label`, `.stat-value`, `.stat-icon`.
- Кнопки: `.btn-primary`, `.btn-secondary`, `.btn-ghost`, `.btn-danger`, `.btn-danger-soft`, `.btn-pink`; размеры `.btn-sm`, `.btn-icon`.
- Формы: `.label`, `.input`, `.select`, `.textarea`, `.hint`, `.field-error`, `.is-invalid`, `.checkbox`, `.switch` (`role="switch" :aria-checked`), `.input-icon` (иконка `<i>` + `.input`).
- Бейджи: `.badge` + `.badge-neutral|info|sea|warn|success|pink|danger`; чипы-фильтры `.chip` / `.chip.active`.
- Таблица: `.table-wrap > table.table`; на мобильных вместо таблицы — список `.list-row` (см. orders.html: `hidden md:block` / `md:hidden`).
- Модалка: `.modal-backdrop > .modal > .modal-header/.modal-body/.modal-footer` (на телефоне выезжает снизу).
- Меню: `.menu`, `.menu-item`. Вкладки: `.tabs` + `.tab.active`.
- Пустое состояние: `.empty-state` с `<img src="/admin/static/img/jelly.webp">`, `<h3>`, `<p>`.
- Загрузка: `.skeleton`. Прогресс: `.progress > span[style=width]`.
- Аватар: `.avatar` (инициалы или `<img>`), страна заказа: `.country-tag[data-c="KR"]`.
- Этап клиента в разборе (выкуплен / оплата коробки / получил): `:class="stageBadge(id)"`, `stageInfo(id).emoji/.title`. Статусов разборов больше нет — см. `app/services/razbor.py`.
- Иконки — Font Awesome 6 (`fa-solid fa-…`).

## JS (app.js)

```js
const data = await api("/admin/api/...", { method: "POST", body: {...} }); // бросает ApiError с понятным текстом
toast("Сохранено"); toast("Ошибка", "error"); toastError(e);
if (await confirmAction({ title, message, confirmText, danger: true })) { ... }
can("orders.edit"); fmtDate(iso); fmtDateTime(iso); timeAgo(iso); plural(n, "заказ", "заказа", "заказов");
stageInfo(id) // {id, emoji, title, tone}; stageBadge(id) → классы бейджа
download("/admin/api/.../export") // скачивание файла
```

В шаблонах Jinja доступно `can("perm")` — прячьте кнопки, на которые у роли нет прав
(сервер всё равно проверяет права и вернёт 403).

## Правила

- Mobile-first: всё должно работать на 360px; на `lg` появляется сайдбар.
- Внизу страницы на мобильных — нижняя навигация высотой ~72px: фиксированные панели ставьте выше (`bottom-[72px] lg:bottom-6`).
- Ошибки форм — под полем (`.field-error`), общие — тостом.
- Деструктивные действия — только через `confirmAction({ danger: true })`.
- Тексты — на русском, коротко и по-человечески.
