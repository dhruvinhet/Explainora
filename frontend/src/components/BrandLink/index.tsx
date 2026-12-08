import { forwardRef } from 'react'
import { Link, type LinkProps } from 'react-router-dom'
import logo from '../../assets/explainora-logo.png'
import styles from './BrandLink.module.css'

interface BrandLinkProps extends Omit<LinkProps, 'children' | 'to'> {
  to?: LinkProps['to']
  compactOnSmallScreen?: boolean
}

export const BrandLink = forwardRef<HTMLAnchorElement, BrandLinkProps>(function BrandLink(
  { 'aria-label': label = 'Explainora home', className, compactOnSmallScreen = false, to = '/', ...props },
  ref,
) {
  return (
    <Link {...props} aria-label={label} className={[styles.link, className].filter(Boolean).join(' ')} ref={ref} to={to}>
      <span className={compactOnSmallScreen ? `${styles.artwork} ${styles.compact}` : styles.artwork}>
        <img alt="" draggable={false} width={611} height={160} src={logo} />
      </span>
    </Link>
  )
})
