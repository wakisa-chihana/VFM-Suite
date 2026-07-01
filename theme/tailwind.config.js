module.exports = {
  content: [
    '../templates/**/*.html',
    '../userManagement/**/*.py',
    '../vfmBatchProcessing/**/*.py',
    '../vfmDigitalSystem/**/*.py',
    '../vfmSuite/**/*.py',
    '../staticfiles/**/*.js',
  ],
  darkMode: 'class',
  theme: {
    extend: {
      fontFamily: {
        sans: ['Inter', 'system-ui', 'sans-serif'],
      },
      colors: {
        primary: 'var(--primary)',
        secondary: 'var(--secondary)',
      },
    },
  },
  plugins: [],
};
