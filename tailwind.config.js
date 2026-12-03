/** Tailwind для админки SEABLUU.
 * Цвета берутся из CSS-переменных (app/static/css/app.src.css), поэтому
 * светлая и тёмная темы переключаются без дублирования классов.
 * После правки шаблонов: npm run build:css
 */
const v = (name) => `rgb(var(--${name}) / <alpha-value>)`;

module.exports = {
  content: ["./app/templates/**/*.html", "./app/static/js/**/*.js"],
  darkMode: ["class", '[data-theme="dark"]'],
  theme: {
    extend: {
      fontFamily: {
        sans: ["Nunito", "ui-rounded", "system-ui", "-apple-system", "Segoe UI", "sans-serif"],
        display: ["Nunito", "ui-rounded", "system-ui", "sans-serif"],
      },
      colors: {
        bg: v("bg"),
        surface: v("surface"),
        "surface-2": v("surface-2"),
        "surface-3": v("surface-3"),
        ink: v("ink"),
        "ink-2": v("ink-2"),
        "ink-3": v("ink-3"),
        line: v("line"),
        primary: v("primary"),
        "primary-soft": v("primary-soft"),
        ocean: {
          50: v("ocean-50"), 100: v("ocean-100"), 200: v("ocean-200"), 300: v("ocean-300"),
          400: v("ocean-400"), 500: v("ocean-500"), 600: v("ocean-600"), 700: v("ocean-700"),
          800: v("ocean-800"), 900: v("ocean-900"),
        },
        aqua: { DEFAULT: v("aqua"), soft: v("aqua-soft"), ink: v("aqua-ink") },
        blush: { DEFAULT: v("blush"), soft: v("blush-soft"), ink: v("blush-ink") },
        star: { DEFAULT: v("star"), soft: v("star-soft"), ink: v("star-ink") },
        mint: { DEFAULT: v("mint"), soft: v("mint-soft"), ink: v("mint-ink") },
        danger: { DEFAULT: v("danger"), soft: v("danger-soft"), ink: v("danger-ink") },
      },
      borderRadius: { xl: "14px", "2xl": "18px", "3xl": "24px" },
      boxShadow: {
        card: "0 1px 2px rgb(var(--shadow) / 0.06), 0 8px 24px -12px rgb(var(--shadow) / 0.18)",
        pop: "0 12px 40px -12px rgb(var(--shadow) / 0.35)",
        glow: "0 6px 20px -6px rgb(var(--ocean-500) / 0.55)",
      },
      keyframes: {
        bob: { "0%,100%": { transform: "translateY(0)" }, "50%": { transform: "translateY(-6px)" } },
        "fade-up": { from: { opacity: 0, transform: "translateY(6px)" }, to: { opacity: 1, transform: "none" } },
      },
      animation: { bob: "bob 4s ease-in-out infinite", "fade-up": "fade-up .25s ease-out both" },
    },
  },
  plugins: [],
};
