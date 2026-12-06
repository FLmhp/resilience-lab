import type { ReactNode } from "react";

import { Icon } from "./Icon";

export function PageHeader({
  title,
  sub,
  actions
}: {
  title: ReactNode;
  sub?: ReactNode;
  actions?: ReactNode;
}) {
  return (
    <header className="page-head">
      <div className="page-head__text">
        <h1>{title}</h1>
        {sub ? <p className="page-head__sub">{sub}</p> : null}
      </div>
      {actions ? <div className="page-head__actions">{actions}</div> : null}
    </header>
  );
}

export function Panel({
  title,
  aside,
  children,
  className = ""
}: {
  title?: ReactNode;
  aside?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section className={`panel ${className}`.trim()}>
      {title || aside ? (
        <div className="panel__head">
          {typeof title === "string" ? <h2>{title}</h2> : title}
          {aside ? <div className="panel__aside">{aside}</div> : null}
        </div>
      ) : null}
      {children}
    </section>
  );
}

export function LoadingState({ label = "Loading from the host…" }: { label?: string }) {
  return (
    <div className="state state--loading" role="status" aria-live="polite">
      <span className="spinner" aria-hidden="true" />
      <span>{label}</span>
    </div>
  );
}

export function EmptyState({
  title,
  children
}: {
  title: string;
  children?: ReactNode;
}) {
  return (
    <div className="state state--empty">
      <Icon name="dash" size={18} />
      <div>
        <strong>{title}</strong>
        {children ? <div className="state__text">{children}</div> : null}
      </div>
    </div>
  );
}

export function TableScroll({
  label,
  children,
  className = ""
}: {
  label: string;
  children: ReactNode;
  className?: string;
}) {
  return (
    <div
      className={`table-scroll ${className}`.trim()}
      tabIndex={0}
      role="region"
      aria-label={label}
    >
      {children}
    </div>
  );
}
