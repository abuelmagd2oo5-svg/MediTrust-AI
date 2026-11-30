/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{js,jsx}'],
  theme: {
    extend: {
      colors: {
        teal: '#0D9488',
        navy: '#0F172A',
        slate: '#F8FAFC',
        crimson: '#E11D48',
        emerald: '#10B981',
      },
    },
  },
  plugins: [],
}
