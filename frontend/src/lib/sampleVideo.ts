// The public sample on the landing page: a real, unedited Explainora output
// from the team's own test run (job 78ad77709526), with the exact input that
// produced it. The hero lightbox and the sample section share this record so
// the question shown always matches the video that plays.
export const SAMPLE_VIDEO = {
  prompt: 'How do noise-cancelling headphones work',
  audience: 'Beginner',
  length: '30 seconds',
  duration: '0:30',
  url: '/demo/noise-cancelling-headphones.mp4',
  poster: '/demo/noise-cancelling-headphones-poster.webp',
  scenes: [
    'Headphones cancel plane noise',
    'Phase-flip cancellation',
    'How noise-cancelling headphones work',
  ],
} as const
