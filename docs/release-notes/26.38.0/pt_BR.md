### Adicionado

- **Cenas:**
  - Agora é possível usar a janela de um aplicativo como fonte em uma cena. Em **Fontes**, escolha **Adicionar fonte → Captura de janela…**. O Solin memoriza a janela e tenta retomar a captura quando ela é reaberta. No Linux, a captura funciona com janelas do X11 ou XWayland.
  - A imagem das câmeras pode ser corrigida no próprio Solin, com ajustes de brilho, contraste, saturação, gama, matiz e nitidez. Clique com o botão direito na câmera e escolha **Ajustar imagem…**. Os ajustes valem para todas as cenas que usam a câmera.

### Alterado

- **Navegador:** O botão que aparece ao passar o mouse sobre uma imagem ou vídeo da página agora projeta a mídia com um clique, sem abrir o diálogo de download. Para salvar ou adicionar a uma reunião ou playlist, clique com o botão direito na própria imagem ou vídeo.
- **Sala online (beta):**
  - Se a página do **Palco** ou do **Moderador** perder a conexão, um aviso em destaque informa se é preciso verificar a internet do aparelho ou o computador com o Solin. A página se reconecta sozinha.
  - Na página do **Palco**, um ícone de mão aparece ao lado do nome de quem quer comentar.
- **OBS Studio:** Com o painel fixado embaixo, as miniaturas das cenas ficam em uma única linha e ocupam toda a largura. Enquanto a cena de mídia estiver no ar, clique com o botão direito em outra cena para escolher a de retorno.

### Corrigido

- **Monitores no macOS:** A projeção e o relógio podiam abrir na tela principal em vez do monitor escolhido. Dependendo da configuração de Spaces do macOS, a tela principal também podia ficar preta durante a projeção.
- **Recorte de fontes nas cenas:** Ao recortar uma câmera ou outra fonte arrastando a borda com `Alt` (`Option` no macOS), a imagem podia se mover ou mudar de tamanho. Agora, só a parte recortada sai, e o restante permanece no lugar.
- **Menu das cenas:** Ao clicar com o botão direito em uma cena no painel flutuante, o menu da fonte que estava atrás dele podia abrir no lugar do menu da cena.
- **Tema:** Ao alternar entre claro e escuro, algumas janelas podiam manter o fundo anterior, o que dificultava a leitura.
