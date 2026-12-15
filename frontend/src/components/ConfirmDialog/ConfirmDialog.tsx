import { useEffect, useId, useRef, type ReactNode } from 'react'
import { Button } from '../Button/Button'
import styles from './ConfirmDialog.module.css'

interface ConfirmDialogProps {
  open: boolean
  title: string
  children: ReactNode
  confirmLabel: string
  busyLabel?: string
  busy?: boolean
  error?: string
  onConfirm: () => void
  onCancel: () => void
}

/**
 * A modal confirmation (native <dialog>: focus is trapped, Escape cancels,
 * focus returns to the opener when it closes). The cancel button gets focus
 * first so a stray Enter never confirms a destructive action.
 */
export function ConfirmDialog({ open, title, children, confirmLabel, busyLabel, busy = false, error, onConfirm, onCancel }: ConfirmDialogProps) {
  const ref = useRef<HTMLDialogElement>(null)
  const cancelRef = useRef<HTMLButtonElement>(null)
  const titleId = useId()

  useEffect(() => {
    const dialog = ref.current
    if (!dialog) return
    if (open && !dialog.open) {
      dialog.showModal()
      cancelRef.current?.focus()
    } else if (!open && dialog.open) {
      dialog.close()
    }
  }, [open])

  return (
    <dialog
      aria-labelledby={titleId}
      className={styles.dialog}
      onCancel={(event) => { event.preventDefault(); if (!busy) onCancel() }}
      onClick={(event) => { if (event.target === event.currentTarget && !busy) onCancel() }}
      ref={ref}
    >
      <div className={styles.card}>
        <h2 id={titleId}>{title}</h2>
        <div className={styles.body}>{children}</div>
        {error && <p className={styles.error} role="alert">{error}</p>}
        <div className={styles.actions}>
          <button className={styles.cancel} disabled={busy} onClick={onCancel} ref={cancelRef} type="button">Cancel</button>
          <Button className={styles.confirm} disabled={busy} onClick={onConfirm}>{busy ? (busyLabel ?? confirmLabel) : confirmLabel}</Button>
        </div>
      </div>
    </dialog>
  )
}
