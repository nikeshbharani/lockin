<svg xmlns="http://www.w3.org/2000/svg" width="512" height="512" viewBox="0 0 512 512">
  <title>LockIN</title>
  <desc>LockIN's mark in the theme's colors: a check between square brackets, the brackets in the main color and the check in the highlight, each piece with a hard shadow, on a transparent background.</desc>
  <defs>
    <linearGradient id="main" x1="0" y1="0" x2="1" y2="1">
      <stop stop-color="{{ icon_main }}"/>
      <stop offset="1" stop-color="{{ icon_main_end }}"/>
    </linearGradient>
  </defs>
  <!-- The brackets; one hard shadow per piece, as Omarchy's other icons. -->
  <path d="M96 124Q96 96 124 96H200Q216 96 216 112V132Q216 148 200 148H150V364H200Q216 364 216 380V400Q216 416 200 416H124Q96 416 96 388Z" fill="{{ icon_shadow }}" transform="translate(0 8)"/>
  <path d="M416 124Q416 96 388 96H312Q296 96 296 112V132Q296 148 312 148H362V364H312Q296 364 296 380V400Q296 416 312 416H388Q416 416 416 388Z" fill="{{ icon_shadow }}" transform="translate(0 8)"/>
  <path d="M96 124Q96 96 124 96H200Q216 96 216 112V132Q216 148 200 148H150V364H200Q216 364 216 380V400Q216 416 200 416H124Q96 416 96 388Z" fill="url(#main)"/>
  <path d="M416 124Q416 96 388 96H312Q296 96 296 112V132Q296 148 312 148H362V364H312Q296 364 296 380V400Q296 416 312 416H388Q416 416 416 388Z" fill="url(#main)"/>
  <!-- The check, in the highlight. -->
  <path d="M176 266L234 322L340 194" fill="none" stroke="{{ icon_shadow }}" stroke-width="50" stroke-linecap="round" stroke-linejoin="round" transform="translate(0 8)"/>
  <path d="M176 266L234 322L340 194" fill="none" stroke="{{ icon_mark }}" stroke-width="50" stroke-linecap="round" stroke-linejoin="round"/>
</svg>
