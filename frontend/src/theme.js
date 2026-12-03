import { createContext, useContext } from 'react';

export const ThemeContext = createContext({
  theme: 'dark',
  isLight: false,
});

export function useTheme() {
  return useContext(ThemeContext);
}
