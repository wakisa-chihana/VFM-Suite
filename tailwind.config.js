/** @type {import('tailwindcss').Config} */
module.exports = {
  content: [
    './templates/**/*.html',
    './userManagement/**/*.py',
    './vfmBatchProcessing/**/*.py',
    './vfmDigitalSystem/**/*.py',
    './vfmSuite/**/*.py',
    './staticfiles/**/*.js',
  ],
  darkMode: 'class',
  theme: {
    extend: {
      fontFamily: {
        sans: ['Inter', 'system-ui', 'sans-serif'],
      },
      screens: {
        xs: '380px',
      },
      colors: {
        primary: {
          DEFAULT: '#f97316',
          50: '#fff7ed',
          100: '#ffedd5',
          200: '#fed7aa',
          300: '#fdba74',
          400: '#fb923c',
          500: '#f97316',
          550: '#ed6d13',
          600: '#ea580c',
          650: '#d94d0b',
          700: '#c2410c',
          800: '#9a3412',
          900: '#7c2d12',
          950: '#431407',
        },
        secondary: 'var(--secondary)',
      },
    },
  },
  plugins: [],
};
