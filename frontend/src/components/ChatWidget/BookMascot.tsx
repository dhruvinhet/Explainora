/* From Uiverse.io by vinodjangid07 - https://uiverse.io/vinodjangid07/tall-termite-75
 * MIT License, Copyright (c) vinodjangid07 (Vinod Jangid)
 */
import { useId } from 'react'
import styles from './BookMascot.module.css'

export function BookMascot() {
  const eyeClip = useId()

  return (
    <span aria-hidden="true" className={styles.bookWrapper}>
      <svg className={styles.book} fill="white" viewBox="0 0 126 75">
        <defs>
          <clipPath id={eyeClip}>
            <ellipse cy="31" rx="12" ry="17" />
          </clipPath>
        </defs>
        <g className={styles.edge} strokeWidth="5">
          <rect rx="7.5" height="70" width="121" y="2.5" x="2.5" />
          <line x1="63.5" x2="63.5" y2="75" />
        </g>
        <g className={styles.ink} strokeLinecap="round" strokeWidth="4">
          <path d="M16 64H50" />
          <path d="M110 64H76" />
        </g>
        {[33, 93.5].map((x, index) => (
          <g key={x} transform={`translate(${x} 0)`}>
            <g className={styles.eye}>
              <ellipse cy="31" rx="12" ry="17" stroke="black" strokeWidth="2.6" />
              <ellipse cy="41.5" rx="7" ry="9" fill="black" clipPath={`url(#${eyeClip})`} />
              <circle cx={index ? 2 : -2} cy="36.5" r="2.6" />
            </g>
            <g className={styles.smileEye} fill="black" transform={`translate(0 -5) scale(${index ? -1 : 1} 1)`}>
              <path d="M-14 40C-12 40-11 39-10 38C-12 38.2-13.5 37.5-14.5 36C-11.8 36.7-10.1 36-8.4 34.7C-4.9 32.1-.9 31.2 2.8 32.3C8.2 33.9 11.5 37.5 12.4 41.6C8.4 38.4 4 36.7 0.3 36.7C-3.8 36.7-8 40.2-11.7 40.9C-12.9 41.1-13.7 41-14 40Z" />
              <path d="M-1 30C4 28 8 30 10 33C7 31 3.7 29.9-1 30Z" />
            </g>
          </g>
        ))}
      </svg>
    </span>
  )
}
