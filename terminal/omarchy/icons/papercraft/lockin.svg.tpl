<svg xmlns="http://www.w3.org/2000/svg" width="512" height="512" viewBox="0 0 512 512">
  <title>LockIN</title>
  <desc>LockIN's mark in the theme's colors: a check between square brackets on a dark card, the brackets in the main color and the check in the highlight, each piece with a hard shadow, as Foot's terminal window.</desc>
  <defs>
    <linearGradient id="main" x1="0" y1="0" x2="1" y2="1">
      <stop stop-color="{{ icon_main }}"/>
      <stop offset="1" stop-color="{{ icon_main_end }}"/>
    </linearGradient>
  </defs>
  <g transform="translate(256 256) scale(1.2) translate(-256 -256)">
    <!-- The card; one hard shadow, as Foot's window. -->
    <rect x="84" y="84" width="344" height="344" rx="26" fill="{{ icon_shadow }}" transform="translate(0 8)"/>
    <rect x="84" y="84" width="344" height="344" rx="26" fill="{{ icon_body }}" stroke="{{ icon_edge }}" stroke-width="3"/>
    <!-- The brackets, standing clear of the check. -->
    <path d="M148 180Q148 168 160 168H202Q214 168 214 180V190Q214 202 202 202H182V310H202Q214 310 214 322V332Q214 344 202 344H160Q148 344 148 332Z" fill="{{ icon_shadow }}" transform="translate(0 6)"/>
    <path d="M364 180Q364 168 352 168H310Q298 168 298 180V190Q298 202 310 202H330V310H310Q298 310 298 322V332Q298 344 310 344H352Q364 344 364 332Z" fill="{{ icon_shadow }}" transform="translate(0 6)"/>
    <path d="M148 180Q148 168 160 168H202Q214 168 214 180V190Q214 202 202 202H182V310H202Q214 310 214 322V332Q214 344 202 344H160Q148 344 148 332Z" fill="url(#main)"/>
    <path d="M364 180Q364 168 352 168H310Q298 168 298 180V190Q298 202 310 202H330V310H310Q298 310 298 322V332Q298 344 310 344H352Q364 344 364 332Z" fill="url(#main)"/>
    <!-- The check, in the highlight. -->
    <path d="M214 260L245 291L300 226" fill="none" stroke="{{ icon_shadow }}" stroke-width="32" stroke-linecap="round" stroke-linejoin="round" transform="translate(0 6)"/>
    <path d="M214 260L245 291L300 226" fill="none" stroke="{{ icon_mark }}" stroke-width="32" stroke-linecap="round" stroke-linejoin="round"/>
  </g>
</svg>
