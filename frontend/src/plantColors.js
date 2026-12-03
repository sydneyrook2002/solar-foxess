export const PLANT_PALETTE_DARK = ['#55d4ef', '#ffc264', '#b79cff', '#34d399', '#fb7185', '#38bdf8'];
export const PLANT_PALETTE_LIGHT = ['#00728e', '#a55b08', '#6d40a8', '#15803d', '#be123c', '#0369a1'];

export function plantPalette(isLight) {
  return isLight ? PLANT_PALETTE_LIGHT : PLANT_PALETTE_DARK;
}

export function buildPlantColorMap(names = [], isLight = false) {
  const palette = plantPalette(isLight);
  const map = {};
  names.forEach((name, idx) => {
    map[name] = palette[idx % palette.length];
  });
  return map;
}
