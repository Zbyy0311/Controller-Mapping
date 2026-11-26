import { useSyncExternalStore } from 'react';
import { Moon, Sun } from 'lucide-react';
import { getTheme, setTheme, subscribeTheme } from '../theme';

export default function ThemeSwitcher() {
  const theme = useSyncExternalStore(subscribeTheme, getTheme);
  return <div className="theme-picker">
    <span className="theme-picker-label">界面外观</span>
    <div className="theme-options" role="group" aria-label="界面外观">
      <button className={`theme-option ${theme === 'light' ? 'selected' : ''}`} aria-label="使用浅色界面" aria-pressed={theme === 'light'} title="浅色界面" onClick={() => setTheme('light')}><Sun size={14} aria-hidden="true" /><span>浅色</span></button>
      <button className={`theme-option ${theme === 'dark' ? 'selected' : ''}`} aria-label="使用黑色界面" aria-pressed={theme === 'dark'} title="黑色界面" onClick={() => setTheme('dark')}><Moon size={14} aria-hidden="true" /><span>黑色</span></button>
    </div>
  </div>;
}
