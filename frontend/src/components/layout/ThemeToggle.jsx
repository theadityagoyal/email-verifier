import { Moon, Sun } from 'lucide-react';
import { useTheme, toggleTheme } from '@/styles/theme';

export default function ThemeToggle() {
  const theme = useTheme();
  const isDark = theme.dark;

  return (
    <button
      onClick={toggleTheme}
      aria-label={isDark ? 'Switch to light mode' : 'Switch to dark mode'}
      className="rounded-lg p-2 text-[var(--foreground-muted)] hover:bg-[var(--muted)] hover:text-[var(--foreground)] transition-colors duration-200 cursor-pointer focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]"
    >
      {isDark ? (
        <Sun className="h-5 w-5" style={{ color: theme.warning }} aria-hidden="true" />
      ) : (
        <Moon className="h-5 w-5" style={{ color: theme.foreground }} aria-hidden="true" />
      )}
    </button>
  );
}