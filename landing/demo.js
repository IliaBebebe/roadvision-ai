(() => {
  'use strict';

  const section = document.querySelector('.demo');
  if (!section) return;

  const examples = {
    D00: {
      title: 'Продольная трещина',
      description: 'Трещина вдоль направления движения. Сравнение кадров помогает проверить протяжённый дефект и его принадлежность одному наблюдению.',
      alt: 'Иллюстрация продольной трещины в асфальте',
    },
    D10: {
      title: 'Поперечная трещина',
      description: 'Трещина поперёк направления движения. Оператор рассматривает исходный кадр и проверяет предложенный моделью класс.',
      alt: 'Иллюстрация поперечной трещины в асфальте',
    },
    D20: {
      title: 'Сетчатые трещины',
      description: 'Группа связанных трещин образует сетку на поверхности. Разметка выделяет участок, который требует проверки оператором.',
      alt: 'Иллюстрация сетчатых трещин в асфальте',
    },
    D40: {
      title: 'Выбоина',
      description: 'Локальное разрушение покрытия. Исходный снимок помогает оператору оценить находку и подтвердить её класс.',
      alt: 'Иллюстрация выбоины в асфальте',
    },
  };

  const frame = section.querySelector('#demo-frame');
  const frameView = section.querySelector('.demo-frame-view');
  const title = section.querySelector('#demo-defect-title');
  const description = section.querySelector('#demo-defect-description');
  const codeLabel = section.querySelector('#demo-defect-code');
  const annotationLabel = section.querySelector('.demo-annotation span');
  const defectButtons = section.querySelectorAll('[data-demo-defect]');
  const frameButtons = section.querySelectorAll('[data-demo-frame]');

  function selectDefect(code) {
    const example = examples[code];
    if (!example || !frame || !frameView || !title || !description || !codeLabel) return;

    defectButtons.forEach(button => {
      button.setAttribute('aria-pressed', String(button.dataset.demoDefect === code));
    });
    frame.src = new URL(`${code.toLowerCase()}.webp`, frame.src).href;
    frame.alt = example.alt;
    frameView.dataset.defect = code;
    title.textContent = example.title;
    description.textContent = example.description;
    codeLabel.textContent = code;
    if (annotationLabel) annotationLabel.textContent = code;
  }

  defectButtons.forEach(button => {
    button.addEventListener('click', () => selectDefect(button.dataset.demoDefect));
    button.disabled = false;
  });

  frameButtons.forEach(button => {
    button.addEventListener('click', () => {
      if (!frameView) return;
      frameView.dataset.frameMode = button.dataset.demoFrame;
      frameButtons.forEach(other => {
        other.setAttribute('aria-pressed', String(other === button));
      });
    });
    button.disabled = false;
  });

  const canvas = section.querySelector('#demo-map-canvas');
  if (!(canvas instanceof HTMLCanvasElement)) return;
  const context = canvas.getContext('2d');
  if (!context) return;

  function drawMap() {
    const bounds = canvas.getBoundingClientRect();
    if (bounds.width === 0 || bounds.height === 0) return;

    const ratio = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.round(bounds.width * ratio);
    canvas.height = Math.round(bounds.height * ratio);
    context.setTransform(ratio, 0, 0, ratio, 0, 0);
    const width = bounds.width;
    const height = bounds.height;
    const styles = getComputedStyle(section);
    const contour = styles.getPropertyValue('--demo-contour').trim();
    const road = styles.getPropertyValue('--demo-road').trim();
    const route = styles.getPropertyValue('--accent').trim();

    context.clearRect(0, 0, width, height);
    context.lineWidth = 1;
    context.strokeStyle = contour;

    // Abstract contour lines give the scheme a terrain texture without geodata.
    for (let line = -5; line < 24; line += 1) {
      context.beginPath();
      for (let step = 0; step <= 80; step += 1) {
        const x = step / 80 * width;
        const wave = Math.sin(step * 0.1 + line * 0.27) * height * 0.075;
        const broad = Math.cos(step * 0.056 - line * 0.15) * height * 0.13;
        const y = line * height / 17 + wave + broad;
        if (step === 0) context.moveTo(x, y);
        else context.lineTo(x, y);
      }
      context.stroke();
    }

    context.strokeStyle = road;
    context.lineWidth = 20;
    context.lineCap = 'round';
    context.lineJoin = 'round';
    drawRoute(width, height);
    context.stroke();

    context.strokeStyle = route;
    context.lineWidth = 3;
    drawRoute(width, height);
    context.stroke();
  }

  function drawRoute(width, height) {
    context.beginPath();
    context.moveTo(width * 0.1, height * 0.77);
    context.bezierCurveTo(width * 0.12, height * 0.56, width * 0.19, height * 0.52, width * 0.24, height * 0.58);
    context.bezierCurveTo(width * 0.33, height * 0.69, width * 0.32, height * 0.29, width * 0.43, height * 0.34);
    context.bezierCurveTo(width * 0.53, height * 0.4, width * 0.53, height * 0.72, width * 0.63, height * 0.64);
    context.bezierCurveTo(width * 0.72, height * 0.57, width * 0.71, height * 0.26, width * 0.81, height * 0.28);
    context.bezierCurveTo(width * 0.87, height * 0.29, width * 0.85, height * 0.16, width * 0.92, height * 0.14);
  }

  drawMap();
  if ('ResizeObserver' in window) {
    const observer = new ResizeObserver(drawMap);
    observer.observe(canvas);
  } else {
    window.addEventListener('resize', drawMap, { passive: true });
  }
})();
