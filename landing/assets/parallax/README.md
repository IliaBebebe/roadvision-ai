# Изображения для параллакса RoadVision AI

Текущая сцена использует три изображения из Google Gemini, переданные 10 декабря 2026 года. WebP сохраняют исходный размер 1344 × 756. У велосипедиста и отражателя сохранён альфа-канал. Оригиналы находятся в локальной папке `landing/.parallax-source/`.

Откройте [Gemini](https://gemini.google.com/), выберите Images и последовательно создайте три слоя по промптам ниже. Каждый промпт вставляйте целиком. Скачивайте изображение в полном доступном размере.

## План кадра

Одна сцена первого экрана. Документальная фотография мокрой дороги в синий час, графитовый асфальт, тёмная зелень и мягкий янтарный свет справа. Все слои используют один горизонтальный холст 16:9, желательно 3840 × 2160. Начало координат в левом верхнем углу.

| Слой | Композиция | Файл на сайте |
| --- | --- | --- |
| Дальний | Дорога уходит к точке около x=66%, y=45%. Слева x=0–48%, y=8–86% остаётся спокойная тёмная зона для заголовка, описания и кнопок. | `scene.webp`, непрозрачный |
| Средний | Велосипедист со спины справа, x=63–87%, y=38–100%. Колёса стоят на дороге, нижний край заднего колеса слегка выходит за холст. | `cyclist.webp`, с прозрачностью |
| Ближний | Узкий дорожный столбик с янтарным отражателем у правого края x=92–100%, y=58–100%. Немного придорожной растительности в нижнем правом углу. | `foreground.webp`, с прозрачностью |

Камера смотрит вперёд с высоты велосипедиста. При прокрутке дальний план смещается медленнее велосипедиста, ближний план быстрее. Камера продолжает движение вперёд к дороге, затем открывается следующий раздел лендинга. Левая зона с текстом и точка схода остаются свободными.

Сохраняйте полный холст у каждого слоя. Размер, соотношение сторон, положение объектов и направление света должны совпадать. Общая сцена масштабируется целиком с запасом по краям, поэтому края вырезанных объектов должны уходить за правую или нижнюю границу. На мобильном экране часть широкого кадра будет обрезана, её следует проверить в собранном лендинге.

## 1. Дорога

Вложение для первого промпта не требуется. После генерации проверьте свободную левую часть и положение дороги. Сохраните исходник как `roadvision-scene.png` в `landing/.parallax-source/`. Если Gemini скачал JPEG, сохраните исходное расширение и используйте его в командах ниже.

```text
Create a full-bleed horizontal 16:9 documentary photograph for RoadVision AI, ideally 3840 × 2160: a wet charcoal asphalt road through dark roadside greenery at blue hour, viewed forward from a cyclist's eye height, with restrained warm amber light arriving from the right and believable road cracks. Put the road's vanishing point around 66% of the frame width and 45% of its height; keep the entire left 48% from 8% to 86% of frame height calm, dark and low-detail for a large pale headline, paragraph and buttons, and keep the lower-right road and extreme right verge available for separately composited objects. Show the complete environment behind those areas, with an opaque background, no cyclist, bicycle, handlebars, phone, foreground reflector post, lettering, logos or interface graphics.
```

## 2. Велосипедист

Создайте новый запрос Images и прикрепите **скачанный `roadvision-scene.png`**. Скачайте результат как `roadvision-cyclist.png` в ту же папку исходников. Проверьте, что это PNG с настоящим альфа-каналом.

```text
Using the attached RoadVision AI road photograph as the exact reference for camera height, perspective, scale and cool blue-hour lighting with soft amber light from the right, create only a realistic helmeted cyclist seen from behind riding away on a practical bicycle, with a small phone securely mounted on the handlebars and no readable screen text. Preserve the full horizontal 16:9 reference canvas without cropping or centering the subject: place the entire cyclist and bicycle within x=63–87% and y=38–100%, with convincing wheel contact on the reference road, a subtle local contact shadow, and the lowest edge of the rear wheel just bleeding beyond the bottom border; leave the left 58% and the distant vanishing point fully empty. Export a full-canvas RGBA PNG with real alpha transparency everywhere outside the cyclist, bicycle and local contact shadow, including between spokes, with clean natural edges and no solid background, checkerboard image, road patch, white halo, lettering or logos.
```

## 3. Ближний край

Создайте ещё один запрос Images и прикрепите **тот же `roadvision-scene.png`**. Скачайте результат как `roadvision-foreground.png` в папку исходников. Этот слой должен совпадать с перспективой дороги и оставлять велосипедиста видимым.

```text
Using the attached RoadVision AI road photograph as the exact reference for perspective, material texture and cool blue-hour lighting with soft amber light from the right, create only a near-camera roadside delineator post with one restrained amber reflector and a little natural dark verge foliage. Preserve the complete horizontal 16:9 reference canvas without cropping: anchor the narrow post within x=92–100% and y=58–100%, bleeding beyond the right and bottom edges, and keep any foliage within the bottom-right x=87–100%, y=95–100%; leave the cyclist's x=63–87% zone, the road's vanishing point and the left 58% fully empty. Export a full-canvas RGBA PNG with real alpha transparency everywhere outside those objects, clean natural edges and no solid background, checkerboard image, road surface, white halo, lettering or logos.
```

## Подготовка файлов

Положите скачанные исходники в `landing/.parallax-source/`. Папка хранит исходные PNG и остаётся вне статической сборки. Готовые WebP разместите рядом с этим README. Лендинг ожидает следующие пути.

```text
landing/assets/parallax/scene.webp
landing/assets/parallax/cyclist.webp
landing/assets/parallax/foreground.webp
```

Доступный размер 1K тоже подходит. Перед экспортом убедитесь, что все исходники имеют соотношение сторон 16:9 и одинаковый полный холст. Скрипты ниже приводят изображения к 3840 × 2160, поэтому результат из 1K остаётся увеличенным изображением исходного разрешения. Исправляйте неверную композицию в Gemini перед экспортом.

Запускайте команды PowerShell из корня проекта. Они используют локальные инструменты скилла и установленный Node.js 22 или новее. Текущие параметры команд проверены через `layer_pipeline.mjs --help`.

```powershell
$parallaxTools = 'C:/Users/user/.codex/skills/nano-banana-parallax/scripts'
$parallaxPipeline = Join-Path $parallaxTools 'layer_pipeline.mjs'

node $parallaxPipeline inspect-alpha --src 'landing/.parallax-source/roadvision-cyclist.png'
node $parallaxPipeline inspect-alpha --src 'landing/.parallax-source/roadvision-foreground.png'

node $parallaxPipeline export-base --src 'landing/.parallax-source/roadvision-scene.png' --out 'landing/assets/parallax/scene.webp'
node $parallaxPipeline clean-rgba --src 'landing/.parallax-source/roadvision-cyclist.png' --out 'landing/assets/parallax/cyclist.webp' --bleed 16,18,16
node $parallaxPipeline clean-rgba --src 'landing/.parallax-source/roadvision-foreground.png' --out 'landing/assets/parallax/foreground.webp' --bleed 16,18,16

node $parallaxPipeline inspect-alpha --src 'landing/assets/parallax/cyclist.webp'
node $parallaxPipeline inspect-alpha --src 'landing/assets/parallax/foreground.webp'
```

Если Node сообщает об отсутствующих зависимостях скилла, выполните `npm.cmd install --prefix $parallaxTools`, затем повторите команды. Для конвертации используются локальные файлы.

## Проверка перед подключением

- Слева остаётся достаточно тёмного спокойного пространства для последней строки описания и кнопок. Дорога и точка схода видны.
- `inspect-alpha` показывает значительную прозрачную область у обоих передних слоёв. Посмотрите исходные PNG на светлом и тёмном фоне, особенно спицы, контуры шлема и листья. Нарисованная шахматная сетка требует повторной генерации слоя.
- Наложите все три изображения с одинаковым размером и положением. Колёса касаются дороги, масштаб велосипедиста соответствует перспективе, направление света совпадает.
- После `clean-rgba` сохранены тонкие детали велосипеда. Если спицы или тросы исчезли, передайте исходный PNG для отдельной подготовки.
- Проверьте лендинг при 1440 × 900, 1366 × 768 и 390 × 844, в начале и конце первого экрана, а также с уменьшением движения в настройках ОС. Текст, кнопки и велосипедист должны оставаться различимыми.

После добавления трёх файлов выполните обычную сборку лендинга `node landing/build.mjs` или передайте исходники в этот чат для проверки совмещения. Итоговый контраст и композицию можно проверить после получения изображений.

Созданные изображения служат иллюстрацией обследования. Для архива исходников запишите дату, использованный сервис и модель, а также условия использования результата, указанные сервисом на момент генерации.
