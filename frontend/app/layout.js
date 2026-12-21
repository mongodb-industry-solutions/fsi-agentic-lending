import "./globals.css";
import { Providers } from "./providers";
import localFont from 'next/font/local';

// Checked-in variable fonts keep production/Kaniko builds independent of
// Google Fonts network access. Licenses are included alongside the WOFF2 files.
const dmSans = localFont({
  src: './fonts/DMSans-latin.woff2',
  weight: '400 700',
  variable: '--font-body',
  display: 'swap',
});

const manrope = localFont({
  src: './fonts/Manrope-latin.woff2',
  weight: '400 800',
  variable: '--font-display-fallback',
  display: 'swap',
});

const jetbrainsMono = localFont({
  src: './fonts/JetBrainsMono-latin.woff2',
  weight: '400 700',
  variable: '--font-mono-fallback',
  display: 'swap',
});

const sourceCodePro = localFont({
  src: './fonts/SourceCodePro-latin.woff2',
  weight: '400 700',
  variable: '--font-mono',
  display: 'swap',
});

export const metadata = {
  title: "Agentic Lending",
  description:
    "End-to-end agentic lending platform powered by MongoDB Atlas, LangGraph, and Voyage AI",
};

export default function RootLayout({ children }) {
  return (
    <html lang="en" className={`${dmSans.variable} ${manrope.variable} ${jetbrainsMono.variable} ${sourceCodePro.variable}`}>
      <head>
        <link rel="preconnect" href="https://d2va9gm4j17fy9.cloudfront.net" />
        <link
          rel="stylesheet"
          href="https://d2va9gm4j17fy9.cloudfront.net/fonts/euclid-circular-a.css"
        />
      </head>
      <body>
        <Providers>{children}</Providers>
      </body>
    </html>
  );
}
