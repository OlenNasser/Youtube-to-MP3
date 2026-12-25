(() => {
  const stage = document.getElementById('stage');
  const slides = [...stage.querySelectorAll('.slide')];
  const bars = document.getElementById('bars');
  const params = new URLSearchParams(location.hash.slice(1).replace('#', ''));
  const still = params.has('still');
  const film = params.has('film');   // film.py asks for one exact moment at a time
  const calm = still || matchMedia('(prefers-reduced-motion: reduce)').matches;
  const data = JSON.parse(document.getElementById('data').textContent);
  if (still) stage.classList.add('still');
  if (film) stage.classList.add('film');
  slides.forEach(() => bars.append(document.createElement('i')));

  let index = 0, elapsed = 0, last = null, held = false, keyPaused = false;

  function fit() {
    stage.style.fontSize = Math.min(innerWidth / 375, innerHeight / 700, 1.4) * 16 + 'px';
    const content = slides[index].querySelector('.content');
    content.style.scale = '';
    // leave room for the progress bars, then shrink anything still too tall
    const room = innerHeight - 64;
    if (content.offsetHeight > room) content.style.scale = room / content.offsetHeight;
    slides[index].style.paddingTop = '24px';
  }

  const eased = (target, ms) =>
    Math.round(target * (1 - (1 - Math.min(Math.max((ms - 250) / 1300, 0), 1)) ** 3)).toLocaleString('en-US');

  function countUp(slide) {
    if (film) return;
    slide.querySelectorAll('[data-count]').forEach(el => {
      const target = +el.dataset.count, start = performance.now();
      if (calm) { el.textContent = target.toLocaleString('en-US'); return; }
      const step = now => {
        el.textContent = eased(target, now - start);
        if (now - start < 1550 && slide.classList.contains('active')) requestAnimationFrame(step);
      };
      requestAnimationFrame(step);
    });
  }

  function show(i) {
    index = Math.max(0, Math.min(slides.length - 1, i));
    elapsed = 0;
    slides.forEach((s, n) => s.classList.toggle('active', n === index));
    [...bars.children].forEach((b, n) => b.style.setProperty('--p', n < index || (n === index && calm) ? 1 : 0));
    bars.style.color = getComputedStyle(slides[index]).color;
    fit();
    countUp(slides[index]);
  }

  function tick(now) {
    const ms = +slides[index].dataset.ms;
    if (last !== null && !calm && ms && !held && !keyPaused && !document.hidden) {
      elapsed += Math.min(now - last, 100);
      bars.children[index].style.setProperty('--p', Math.min(elapsed / ms, 1));
      if (elapsed >= ms) show(index + 1);
    }
    last = now;
    requestAnimationFrame(tick);
  }

  const paused = on => stage.classList.toggle('held', on);
  let downAt = 0, downX = 0, holding = false;
  stage.addEventListener('pointerdown', ev => {
    if (ev.target.closest('button,.saved') || ev.button) return;
    downAt = performance.now(); downX = ev.clientX; holding = true; held = true;
    setTimeout(() => { if (holding && performance.now() - downAt >= 240) paused(true); }, 250);
  });
  const release = ev => {
    if (!holding) return;
    holding = false; held = false; paused(keyPaused);
    if (ev.type !== 'pointerup') return;
    const moved = ev.clientX - downX;
    if (Math.abs(moved) > 50) show(index + (moved < 0 ? 1 : -1));
    else if (performance.now() - downAt < 250) {
      const column = Math.min(innerWidth, 520), left = (innerWidth - column) / 2;
      show(index + (ev.clientX < left + column / 3 ? -1 : 1));
    }
  };
  stage.addEventListener('pointerup', release);
  stage.addEventListener('pointercancel', release);
  stage.addEventListener('contextmenu', ev => { if (!ev.target.closest('.saved')) ev.preventDefault(); });
  addEventListener('keydown', ev => {
    if (ev.target.closest?.('button') && (ev.key === ' ' || ev.key === 'Enter')) return;
    if (ev.key === 'ArrowRight' || ev.key === 'Enter') show(index + 1);
    else if (ev.key === 'ArrowLeft') show(index - 1);
    else if (ev.key === 'Home') show(0);
    else if (ev.key === 'End') show(slides.length - 1);
    else if (ev.key === ' ') { keyPaused = !keyPaused; paused(keyPaused); }
    else return;
    ev.preventDefault();
  });
  addEventListener('resize', fit);

  // The summary card, drawn so it can be saved as a PNG.
  const canvas = document.getElementById('card'), ctx = canvas.getContext('2d');
  const family = '"Avenir Next Condensed","Roboto Condensed","Ubuntu Sans","Ubuntu","Arial Narrow",system-ui,sans-serif';
  const font = (size, weight = 900) => { ctx.font = `${weight} ${size}px ${family}`; };
  function text(value, x, y, width, size, weight) {
    font(size, weight);
    while (size > 30 && ctx.measureText(value).width > width) font(size -= 2, weight);
    if (ctx.measureText(value).width > width) {
      while (value.length > 1 && ctx.measureText(value + '…').width > width) value = value.slice(0, -1);
      value = value.trimEnd() + '…';
    }
    ctx.fillText(value, x, y);
  }
  function draw(picture) {
    ctx.fillStyle = '#15112b'; ctx.fillRect(0, 0, 1080, 1920);
    ctx.strokeStyle = '#2d2658'; ctx.lineWidth = 16;
    for (let r = 120; r < 900; r += 46) { ctx.beginPath(); ctx.arc(1080, 0, r, 0, 7); ctx.stroke(); }
    ctx.fillStyle = '#d9f64b'; text('LINER NOTES', 80, 130, 600, 46);
    ctx.fillStyle = '#f7f0dd'; text(String(data.year), 74, 320, 600, 210);
    ctx.fillStyle = '#ff6a2b'; ctx.fillRect(304, 404, 520, 520);
    if (picture) ctx.drawImage(picture, 280, 380, 520, 520);
    else {   // no cover: draw a record instead
      ctx.fillStyle = '#2438d6'; ctx.fillRect(280, 380, 520, 520);
      ctx.strokeStyle = '#f7f0dd'; ctx.lineWidth = 8;
      for (let r = 30; r < 250; r += 26) { ctx.beginPath(); ctx.arc(540, 640, r, 0, 7); ctx.stroke(); }
    }
    let y = 1030;
    const list = (title, items, x) => {
      ctx.fillStyle = '#ff93c8'; text(title, x, y, 440, 40);
      items.forEach((name, i) => {
        ctx.fillStyle = '#d9f64b'; text(String(i + 1), x, y + 70 + i * 66, 40, 42);
        ctx.fillStyle = '#f7f0dd'; text(name, x + 46, y + 70 + i * 66, 400, 42, 700);
      });
    };
    list('TOP ARTISTS', data.artists, 70);
    list('TOP SONGS', data.songs, 570);
    y += 490;
    ctx.fillStyle = '#ff93c8'; text('MINUTES LISTENED', 70, y, 940, 40);
    ctx.fillStyle = '#d9f64b'; text(data.minutes, 66, y + 150, 940, 170);
    if (data.persona) {
      ctx.fillStyle = '#f7f0dd'; text(data.persona.toUpperCase(), 70, y + 265, 940, 74);
    }
    ctx.fillStyle = '#f7f0dd'; text(data.period, 70, 1870, 940, 34, 600);
  }
  draw(null);
  if (data.image) {
    const picture = new Image();
    picture.onload = () => draw(picture);
    picture.src = data.image;
  }
  let downloads = null;   // only on claude.ai, where ordinary downloads are blocked
  if (window.claude?.use) window.claude.use('downloads').then(d => { downloads = d; }, () => {});
  function showPicture(blob) {   // the picture itself, to hold and save
    const image = new Image();
    image.className = 'saved';
    image.alt = canvas.getAttribute('aria-label');
    image.onload = () => {
      canvas.replaceWith(image);
      document.getElementById('save').textContent = 'Hold the picture to save';
      fit();
    };
    image.src = URL.createObjectURL(blob);
  }
  document.getElementById('save').addEventListener('click', () => {
    if (!canvas.isConnected) return;
    canvas.toBlob(async blob => {
      const name = `liner-notes-${data.year}.png`;
      if (downloads) {
        try { await downloads.save({filename: name, data: blob}); } catch (ignored) { showPicture(blob); }
        return;
      }
      if (window.self !== window.top) return showPicture(blob);
      const file = new File([blob], name, {type: 'image/png'});
      if (navigator.canShare && navigator.canShare({files: [file]}) && matchMedia('(pointer: coarse)').matches) {
        try { await navigator.share({files: [file]}); } catch (ignored) { /* share sheet closed */ }
        return;
      }
      const link = document.createElement('a');
      link.href = URL.createObjectURL(blob); link.download = name;
      document.body.append(link); link.click(); link.remove();
      setTimeout(() => URL.revokeObjectURL(link.href), 10000);
    }, 'image/png');
  });
  document.getElementById('again').addEventListener('click', () => show(0));

  const wanted = parseInt(params.get('slide'), 10);
  show(Number.isNaN(wanted) ? 0 : wanted - 1);
  if (!film) requestAnimationFrame(tick);
  else window.film = {
    // people cannot tap a video on, so it moves a little faster than the page
    lengths: slides.map(s => Math.round((+s.dataset.ms || 10000) * 0.7)),
    show,
    spins: () => document.getAnimations().some(a => a.effect.getComputedTiming().iterations === Infinity),
    at(ms) {
      document.getAnimations().forEach(a => { a.pause(); a.currentTime = ms; });
      slides[index].querySelectorAll('[data-count]').forEach(el => { el.textContent = eased(+el.dataset.count, ms); });
      bars.children[index].style.setProperty('--p', Math.min(ms / window.film.lengths[index], 1));
    },
  };
})();
