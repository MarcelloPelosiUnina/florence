// Costanti di scena (docs/data-contract.md §2) e preset di qualità.

export const AOI = { minX: -1000, maxX: 1000, minZ: -875, maxZ: 875 };
export const CHUNK_SIZE = 250;
export const LAT = 43.7711; // per il calcolo della posizione del sole

export const QUALITY = {
  bassa: {
    label: 'Bassa', pixelRatio: 1, shadows: false, shadowMap: 0, shadowRange: 0,
    drawDistance: 1800, treeFraction: 0.35, orthoSize: 640, anisotropy: 2,
  },
  media: {
    label: 'Media', pixelRatio: 1.25, shadows: true, shadowMap: 2048, shadowRange: 900,
    drawDistance: 3200, treeFraction: 0.7, orthoSize: 1280, anisotropy: 4,
  },
  alta: {
    label: 'Alta', pixelRatio: 2, shadows: true, shadowMap: 4096, shadowRange: 1800,
    drawDistance: 1e9, treeFraction: 1, orthoSize: 1280, anisotropy: 8,
  },
};

export const DEFAULT_QUALITY = 'media';
export const DEFAULT_HOUR = 10.5;
export const MAX_CONCURRENT_CHUNKS = 4;
