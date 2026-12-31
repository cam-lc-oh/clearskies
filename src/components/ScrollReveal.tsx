import { ReactNode } from 'react';

interface ScrollRevealProps {
  children: ReactNode;
  delay?: number;
  className?: string;
  direction?: 'up' | 'down' | 'left' | 'right';
}

const ScrollReveal = ({ children, className }: ScrollRevealProps) => (
  <div className={className ? `animate-fade-in ${className}` : 'animate-fade-in'}>{children}</div>
);

export default ScrollReveal;
