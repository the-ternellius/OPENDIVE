const film = document.querySelector('#film');
const chapters = Array.from(document.querySelectorAll('.chapters a'));
for (const link of document.querySelectorAll('[data-start]')) {
  link.addEventListener('click', event => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    if (link.closest('.chapters')) event.preventDefault();
    film.currentTime = Number(link.dataset.start);
    film.play().catch(() => film.focus({preventScroll: true}));
  });
}
film.addEventListener('timeupdate', () => {
  const active = chapters.filter(link => Number(link.dataset.start) <= film.currentTime).pop();
  for (const link of chapters) {
    if (link === active) link.setAttribute('aria-current', 'true');
    else link.removeAttribute('aria-current');
  }
});
const videos = document.querySelectorAll('video');
for (const video of videos) {
  video.addEventListener('play', () => {
    for (const other of videos) if (other !== video && !other.paused) other.pause();
  });
}

const copy = document.querySelector('#copy');
const commands = document.querySelector('#commands');
copy.hidden = false;
let reset;
copy.addEventListener('click', async () => {
  try {
    await navigator.clipboard.writeText(commands.textContent);
    copy.textContent = 'Copied';
  } catch {
    const range = document.createRange();
    range.selectNodeContents(commands);
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
    copy.textContent = 'Selected · press ⌘C';
  }
  clearTimeout(reset);
  reset = setTimeout(() => { copy.textContent = 'Copy commands'; }, 2400);
});

const scene = document.querySelector('.scene');
const motion = document.querySelector('#motion');
const reduced = matchMedia('(prefers-reduced-motion: reduce)');
let paused = false;
let visible = true;
function updateScene() {
  motion.hidden = reduced.matches;
  motion.setAttribute('aria-label', paused ? 'Play animation' : 'Pause animation');
  motion.firstElementChild.textContent = paused ? '▶' : 'Ⅱ';
  scene.classList.toggle('live', !reduced.matches);
  scene.classList.toggle('paused', paused || !visible);
}
motion.addEventListener('click', () => {
  paused = !paused;
  updateScene();
});
reduced.addEventListener('change', updateScene);
updateScene();
new IntersectionObserver(([entry]) => {
  visible = entry.isIntersecting;
  updateScene();
}).observe(scene);
