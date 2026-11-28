// Petit son « poc » à chaque coup affiché (sound/move.wav, généré par tools/make_move_sound.py).
// Réglages (activé, volume 0 à 100) venus de Python : ⚙ Paramètres, section « Son des pièces ».

const POOL_SIZE = 4; // plusieurs lecteurs : des coups rapprochés (← → maintenues) se chevauchent

const players = Array.from({ length: POOL_SIZE }, () => {
  const audio = new Audio("sound/move.wav");
  audio.preload = "auto";
  return audio;
});
let next = 0;
let enabled = true;
let volume = 0.5;

/** `sound` : { move: bool, volume: 0-100 } (paramètres renvoyés par Python). */
export function configureSound(sound) {
  if (!sound) return;
  enabled = Boolean(sound.move);
  volume = Math.max(0, Math.min(100, Number(sound.volume) || 0)) / 100;
}

/** Joue le « poc » (sans effet s'il est coupé ou à volume nul). */
export function playMove() {
  if (!enabled || volume === 0) return;
  const audio = players[next];
  next = (next + 1) % POOL_SIZE;
  audio.volume = volume;
  audio.currentTime = 0;
  audio.play().catch(() => {}); // lecture refusée (navigateur) : sans importance
}
