import {
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
  type KeyboardEvent,
  type ReactNode,
} from 'react'
import styles from './Menu.module.css'

export interface MenuItem {
  label: string
  onSelect: () => void
  /** Renders as a checkable item (menuitemradio) when defined. */
  checked?: boolean
  disabled?: boolean
  /** A destructive action, shown in the danger colour. */
  danger?: boolean
}

interface MenuProps {
  /** Accessible name of the trigger button. */
  label: string
  children: ReactNode
  items: MenuItem[]
  buttonClassName?: string
  align?: 'start' | 'end'
}

/**
 * Accessible menu button (WAI-ARIA menu pattern): Enter/Space/ArrowDown open
 * it on the first item, ArrowUp opens it on the last, arrows/Home/End move,
 * Escape closes and returns focus to the trigger, Tab or an outside click
 * closes it. Events never bubble to a surrounding card or link.
 */
export function Menu({ label, children, items, buttonClassName, align = 'end' }: MenuProps) {
  const [open, setOpen] = useState(false)
  const [focusIndex, setFocusIndex] = useState(0)
  const rootRef = useRef<HTMLDivElement>(null)
  const buttonRef = useRef<HTMLButtonElement>(null)
  const itemRefs = useRef<Array<HTMLButtonElement | null>>([])
  const menuId = useId()
  const enabled = items.map((item, index) => (item.disabled ? -1 : index)).filter((index) => index >= 0)

  const close = useCallback((restoreFocus: boolean) => {
    setOpen(false)
    if (restoreFocus) buttonRef.current?.focus()
  }, [])

  const openAt = (index: number) => {
    setFocusIndex(index)
    setOpen(true)
  }

  useEffect(() => {
    if (open) itemRefs.current[focusIndex]?.focus()
  }, [focusIndex, open])

  useEffect(() => {
    if (!open) return
    const onPointerDown = (event: PointerEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) close(false)
    }
    document.addEventListener('pointerdown', onPointerDown)
    return () => document.removeEventListener('pointerdown', onPointerDown)
  }, [close, open])

  const move = (delta: number) => {
    const position = enabled.indexOf(focusIndex)
    const next = enabled[(position + delta + enabled.length) % enabled.length]
    if (next !== undefined) setFocusIndex(next)
  }

  const onButtonKeyDown = (event: KeyboardEvent<HTMLButtonElement>) => {
    event.stopPropagation()
    if (event.key === 'ArrowDown' || event.key === 'Enter' || event.key === ' ') {
      event.preventDefault()
      openAt(enabled[0] ?? 0)
    } else if (event.key === 'ArrowUp') {
      event.preventDefault()
      openAt(enabled[enabled.length - 1] ?? 0)
    } else if (event.key === 'Escape' && open) {
      event.preventDefault()
      close(true)
    }
  }

  const onMenuKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    event.stopPropagation()
    if (event.key === 'ArrowDown') { event.preventDefault(); move(1) }
    else if (event.key === 'ArrowUp') { event.preventDefault(); move(-1) }
    else if (event.key === 'Home') { event.preventDefault(); setFocusIndex(enabled[0] ?? 0) }
    else if (event.key === 'End') { event.preventDefault(); setFocusIndex(enabled[enabled.length - 1] ?? 0) }
    else if (event.key === 'Escape') { event.preventDefault(); close(true) }
    else if (event.key === 'Tab') close(false)
  }

  const select = (item: MenuItem) => {
    if (item.disabled) return
    close(true)
    item.onSelect()
  }

  return (
    <div className={styles.root} ref={rootRef} onClick={(event) => event.stopPropagation()}>
      <button
        aria-controls={open ? menuId : undefined}
        aria-expanded={open}
        aria-haspopup="menu"
        aria-label={label}
        className={buttonClassName}
        onClick={(event) => {
          event.preventDefault()
          if (open) close(false)
          else openAt(enabled[0] ?? 0)
        }}
        onKeyDown={onButtonKeyDown}
        ref={buttonRef}
        type="button"
      >
        {children}
      </button>
      {open && (
        <div aria-label={label} className={`${styles.menu} ${align === 'start' ? styles.start : styles.end}`} id={menuId} onKeyDown={onMenuKeyDown} role="menu">
          {items.map((item, index) => (
            <button
              aria-checked={item.checked === undefined ? undefined : item.checked}
              aria-disabled={item.disabled || undefined}
              className={`${styles.item} ${item.danger ? styles.danger : ''}`}
              key={item.label}
              onClick={(event) => {
                event.preventDefault()
                select(item)
              }}
              ref={(element) => { itemRefs.current[index] = element }}
              role={item.checked === undefined ? 'menuitem' : 'menuitemradio'}
              tabIndex={index === focusIndex ? 0 : -1}
              type="button"
            >
              {item.checked !== undefined && <span aria-hidden="true" className={styles.check}>{item.checked ? '✓' : ''}</span>}
              {item.label}
            </button>
          ))}
        </div>
      )}
    </div>
  )
}
