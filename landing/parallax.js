const hero = document.querySelector('.hero');
const pointerMotion = matchMedia('(hover: hover) and (pointer: fine) and (prefers-reduced-motion: no-preference)');

function resetPointer() {
  hero.style.removeProperty('--pointer-x');
  hero.style.removeProperty('--pointer-y');
}

hero.addEventListener('pointermove', (event) => {
  if (!pointerMotion.matches || event.pointerType !== 'mouse') return;

  const { left, top, width, height } = hero.getBoundingClientRect();
  hero.style.setProperty('--pointer-x', ((event.clientX - left) / width) * 2 - 1);
  hero.style.setProperty('--pointer-y', ((event.clientY - top) / height) * 2 - 1);
}, { passive: true });

hero.addEventListener('pointerleave', resetPointer);
pointerMotion.addEventListener('change', resetPointer);
