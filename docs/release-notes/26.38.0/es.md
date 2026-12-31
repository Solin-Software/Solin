### Añadido

- **Escenas:**
  - Ahora es posible usar la ventana de una aplicación como fuente en una escena. En **Fuentes**, elija **Agregar fuente → Captura de ventana…**. Solin recuerda la ventana e intenta reanudar la captura cuando se vuelve a abrir. En Linux, la captura funciona con ventanas de X11 o XWayland.
  - La imagen de las cámaras se puede corregir en el propio Solin, con ajustes de brillo, contraste, saturación, gamma, tono y nitidez. Haga clic derecho en la cámara y elija **Ajustar imagen…**. Los ajustes se aplican a todas las escenas que usan la cámara.

### Modificado

- **Navegador:** El botón que aparece al pasar el mouse sobre una imagen o un video de la página ahora proyecta el contenido con un clic, sin abrir el cuadro de diálogo de descarga. Para guardarlo o agregarlo a una reunión o lista, haga clic derecho en la propia imagen o en el propio video.
- **Sala en línea (beta):**
  - Si la página de **Plataforma** o de **Moderador** pierde la conexión, un aviso destacado indica si hay que revisar la conexión a Internet del dispositivo o la computadora con Solin. La página se vuelve a conectar sola.
  - En la página de **Plataforma**, un icono de mano aparece junto al nombre de quien quiere comentar.
- **OBS Studio:** Con el panel anclado abajo, las miniaturas de las escenas aparecen en una sola fila y ocupan todo el ancho. Mientras la escena de multimedia esté en vivo, haga clic derecho en otra escena para elegir a cuál volver.

### Corregido

- **Pantallas en macOS:** La proyección y el reloj podían abrirse en la pantalla principal en lugar de la pantalla elegida. Según la configuración de Spaces de macOS, la pantalla principal también podía quedar en negro durante la proyección.
- **Recorte de fuentes en las escenas:** Al recortar una cámara u otra fuente arrastrando el borde con `Alt` (`Option` en macOS), la imagen podía moverse o cambiar de tamaño. Ahora solo se quita la parte recortada, y el resto permanece en su lugar.
- **Menú de las escenas:** Al hacer clic derecho en una escena del panel flotante, el menú de la fuente que estaba detrás podía abrirse en lugar del menú de la escena.
- **Tema:** Al cambiar entre claro y oscuro, algunos cuadros de diálogo podían conservar el fondo anterior, lo que dificultaba la lectura.
