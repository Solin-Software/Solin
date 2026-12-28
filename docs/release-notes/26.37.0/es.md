Solin se ha rediseñado por completo, con una interfaz rehecha desde cero para facilitar el uso antes y durante la reunión. Esta versión también ofrece una reproducción más estable, diversas optimizaciones, la **Sala en línea**, en beta, y el control remoto por Internet.

### Notas de actualización

> [!IMPORTANT]
>
> **Los perfiles y la configuración se importan automáticamente** la primera vez que se abre esta versión. Los archivos originales no se modifican. Al volver a una versión anterior, los datos aparecen como estaban antes de la actualización, sin los cambios posteriores.
>
> **Lo que ya se había descargado de JW.org debe descargarse de nuevo para usarlo sin conexión.** Esto incluye el contenido de las reuniones, las canciones y los videos agregados desde la búsqueda. Los elementos siguen en las reuniones y listas y se pueden reproducir por Internet. Si **Descargar multimedia automáticamente** está activado, el contenido principal de las reuniones de esta semana y la próxima se descarga sin necesidad de hacer nada. Para lo demás, use el botón de la nube junto a cada elemento.
>
> **Solin ahora requiere macOS 14.4 o posterior.** Los Mac que no se puedan actualizar pueden seguir usando Solin 26.36.0.
>
> **Para seguir usando el control remoto en la red local, reinstale el certificado de seguridad** en cada celular o tableta e inicie sesión de nuevo. Siga la guía en **Configuración → Acceso remoto → Configurar un dispositivo**. Los nombres de usuario y las contraseñas siguen siendo los mismos.

### Añadido

- **Nueva interfaz:**
  - Todas las pantallas se han rehecho, y los botones, menús y cuadros de diálogo siguen el mismo patrón en toda la aplicación. También se han mejorado la navegación con el teclado, la accesibilidad y la compatibilidad con el alto contraste.
  - Los paneles de la barra derecha se pueden anclar junto a la página. Así es posible seguir el **Cronómetro** o cambiar de escena desde cualquier lugar de Solin.
  - El nuevo panel **Multimedia** permite reproducir elementos de las reuniones de la semana y de las listas sin salir de la página actual.
  - En **Configuración → General**, es posible reorganizar el menú lateral y elegir un tema que siga el del sistema.
- **Sala en línea (beta):**
  - Las reuniones en línea ahora se pueden hacer desde el propio Solin. Quienes participan a distancia entran mediante un enlace en el navegador, sin instalar nada, y pueden levantar la mano para comentar.
  - En discursos o demostraciones, hasta cuatro participantes remotos pueden aparecer en las pantallas del salón y en la transmisión.
- **Control remoto por Internet:**
  - En **Configuración → Acceso remoto**, elija **Internet** en **Acceso por** para usar Solin Media y Solin Timer incluso fuera de la red del salón.
  - A diferencia de la red local, en este modo el navegador no muestra el aviso de seguridad ni hace falta instalar un certificado.
  - En dispositivos personales, es posible mantener la sesión iniciada durante 30 días.
- **Biblia:**
  - Ahora es posible proyectar textos bíblicos directamente desde Solin, con los versículos, el tema visual y la fuente que se elijan. El texto también se puede agregar a una reunión o lista.
  - En las reuniones y listas, **Agregar multimedia** ahora tiene la opción **Audio de la Biblia**, que permite agregar el audio de los versículos elegidos.
  - La opción **Video de la Biblia**, en el mismo menú, crea un video con el texto de los versículos elegidos y la lectura en audio. Las páginas cambian a medida que avanza la narración.
- **Reloj flotante:** Además de la pantalla completa en un monitor, el reloj del Cronómetro se puede abrir en una ventana flotante, que se puede mover y redimensionar.
- **Automatizaciones:**
  - Con un relé USB compatible (LCUS-1), Solin puede apagar las luces de la plataforma cuando empieza un video y volver a encenderlas cuando termina.
  - El inicio y el fin de un video también pueden enviar un atajo de teclado a otra aplicación, sin que las imágenes activen el comando.
  - Los atajos que controlan Solin, antes disponibles para multimedia, escenas, pantallas y cronómetro, ahora también ajustan el volumen y silencian el sonido.
- **Controles en la barra de tareas de Windows:** Al pasar el mouse sobre el icono de Solin en la barra de tareas, la miniatura de la ventana muestra botones para pausar, reanudar o cambiar de contenido. Así es posible controlar la reproducción mientras otro programa está abierto.

### Modificado

- **Reproducción más estable:** Durante la reproducción, Solin ahora carga los próximos segundos de audio y video antes de que se necesiten. Esto reduce las interrupciones de imagen y sonido en equipos más modestos o cuando la conexión a Internet falla por unos instantes.
- **Movimientos más fluidos:** La proyección ha pasado de 30 a 60 fotogramas por segundo.
- **Reuniones y listas:** Las listas con muchos elementos se abren más rápido, responden mejor durante la edición y usan menos memoria.
- **Composiciones:** El antiguo **Tema del discurso** ahora sirve para crear cualquier imagen con texto y fotos. Las plantillas anteriores siguen disponibles, y la imagen se puede proyectar, guardar como PNG o agregar a una reunión o lista.
- **Recibir archivos por Wi-Fi:** En **Recibir**, varios celulares ahora pueden enviar fotos, videos y otros archivos al equipo al mismo tiempo. El tamaño máximo de cada archivo ha pasado de 2 GB a 8 GB.
- **OBS Studio:** El panel ahora muestra una miniatura de cada escena, en lugar de solo el nombre, lo que ayuda a reconocer la escena correcta antes de cambiar.
- **Calidad de los videos de JW.org:** En **Configuración → Multimedia y archivos**, es posible elegir la calidad de las próximas descargas para ahorrar espacio o tener una imagen mejor.
- **Vista previa en ventana:** Si estaba activada, la ventana que se usa para compartir la proyección se abre de nuevo al iniciar Solin.
- La **[guía del usuario](https://solin.run/guide/)** se ha actualizado para la nueva interfaz.

### Corregido

- **Cámaras IP (RTSP):** La imagen en vivo se mantiene más cerca del tiempo real, sin acumular retraso a lo largo de la reunión.
- **Contenido recortado:** Al repetirse, la reproducción vuelve al punto de inicio elegido y no al principio del archivo.

### Eliminado

- **OBS Studio:** Ya no es posible proyectar la imagen de OBS recibida mediante DistroAV/NDI. El cambio de escenas y la grabación de OBS desde Solin siguen disponibles.
- **Descarga automática al reproducir:** Use el botón de la nube para descargar un elemento o active **Descargar multimedia automáticamente** para preparar las reuniones con antelación.
- **Abrir paneles al pasar el mouse:** Los paneles de escenas y de OBS ahora se abren con un clic y pueden quedar anclados.
- **Encuestas de Zoom:** Solin ya no genera el informe de asistencia a partir de archivos CSV.
