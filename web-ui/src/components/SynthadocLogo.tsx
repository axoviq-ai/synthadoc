// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Peter White / axoviq.com

export function SynthadocLogo({ size = 34 }: { size?: number }) {
    return (
        <svg width={size} height={size} viewBox="0 0 34 34" fill="none" xmlns="http://www.w3.org/2000/svg">
            <defs>
                <linearGradient id="slg" x1="3" y1="3" x2="31" y2="31" gradientUnits="userSpaceOnUse">
                    <stop offset="0%" stopColor="#e0aaff"/>
                    <stop offset="40%" stopColor="#a855f7"/>
                    <stop offset="100%" stopColor="#4f46e5"/>
                </linearGradient>
                <mask id="slm">
                    <circle cx="14" cy="14" r="8.2" fill="white"/>
                    <circle cx="14" cy="14" r="4.8" fill="black"/>
                </mask>
            </defs>
            <circle cx="17" cy="17" r="16" fill="#0b0d1c"/>
            <circle cx="14" cy="14" r="8.2" fill="url(#slg)" mask="url(#slm)"/>
            <circle cx="21.5" cy="21.5" r="5.5" fill="url(#slg)"/>
        </svg>
    );
}
