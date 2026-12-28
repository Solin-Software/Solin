O Solin foi redesenhado por completo, com uma interface refeita do zero para facilitar o uso antes e durante a reunião. Esta versão também traz uma reprodução mais estável, diversas otimizações, a **Sala online**, em beta, e o controle remoto pela internet.

### Notas de atualização

> [!IMPORTANT]
>
> **Os perfis e as configurações são importados automaticamente** na primeira abertura desta versão. Os arquivos originais não são alterados. Ao voltar para uma versão anterior, os dados aparecem como estavam antes da atualização, sem as mudanças feitas depois.
>
> **O que já foi baixado do JW.org precisa ser baixado de novo para uso sem internet.** Isso inclui mídias das reuniões, cânticos e vídeos adicionados pela busca. Os itens continuam nas reuniões e playlists e podem ser reproduzidos pela internet. Se **Baixar mídias automaticamente** estiver ativado, as mídias principais das reuniões desta semana e da próxima são baixadas sem nenhuma ação. Para as demais, use o botão de nuvem ao lado de cada item.
>
> **O Solin agora requer o macOS 14.4 ou posterior.** Macs que não podem ser atualizados podem continuar com o Solin 26.36.0.
>
> **Para continuar usando o controle remoto pela rede local, reinstale o certificado de segurança** em cada celular ou tablet e entre novamente. Siga o guia em **Configurações → Acesso remoto → Configurar um dispositivo**. Os nomes de usuário e as senhas continuam os mesmos.

### Adicionado

- **Nova interface:**
  - Todas as telas foram refeitas, e botões, menus e janelas seguem o mesmo padrão em todo o aplicativo. A navegação pelo teclado, a acessibilidade e o suporte a alto contraste também foram aprimorados.
  - Os painéis da barra à direita podem ser fixados ao lado da página. Assim, é possível acompanhar o **Cronômetro** ou trocar de cena em qualquer lugar do Solin.
  - O novo painel **Mídia** permite reproduzir itens das reuniões da semana e das playlists sem sair da página atual.
  - Em **Configurações → Geral**, é possível reorganizar o menu lateral e escolher um tema que acompanha o do sistema.
- **Sala online (beta):**
  - As reuniões online agora podem ser feitas pelo próprio Solin. Quem participa a distância entra por um link no navegador, sem instalar nada, e pode levantar a mão para comentar.
  - Em discursos ou demonstrações, até quatro participantes remotos podem aparecer nas telas do salão e na transmissão.
- **Controle remoto pela internet:**
  - Em **Configurações → Acesso remoto**, escolha **Internet** em **Acesso via** para usar o Solin Mídia e o Solin Cronômetro mesmo fora da rede do salão.
  - Ao contrário da rede local, nesse modo o navegador não mostra o aviso de segurança nem é preciso instalar um certificado.
  - Em dispositivos pessoais, é possível continuar conectado por 30 dias.
- **Bíblia:**
  - Agora é possível projetar textos bíblicos direto do Solin, escolhendo os versículos, o tema visual e a fonte. O texto também pode ser adicionado a uma reunião ou playlist.
  - Nas reuniões e playlists, **Adicionar mídias** agora tem a opção **Áudio da Bíblia**, que permite adicionar o áudio dos versículos escolhidos.
  - A opção **Vídeo da Bíblia**, no mesmo menu, cria um vídeo com o texto dos versículos escolhidos e a leitura em áudio. As páginas mudam conforme a narração avança.
- **Relógio flutuante:** Além da tela cheia em um monitor, o relógio do Cronômetro pode ser aberto em uma janela flutuante, que pode ser movida e redimensionada.
- **Automações:**
  - Com um relé USB compatível (LCUS-1), o Solin pode apagar a luz do palco quando um vídeo começa e acendê-la de novo quando ele termina.
  - O início e o fim de um vídeo também podem enviar um atalho de teclado para outro aplicativo, sem que imagens acionem o comando.
  - Os atalhos que controlam o Solin, antes disponíveis para mídia, cenas, telas e cronômetro, agora também ajustam o volume e silenciam o som.
- **Controles na barra de tarefas do Windows:** Ao passar o mouse sobre o ícone do Solin na barra de tarefas, a miniatura da janela mostra botões para pausar, continuar ou mudar de mídia. Assim, é possível controlar a reprodução enquanto outro programa está aberto.

### Alterado

- **Reprodução mais estável:** Durante a reprodução, o Solin agora carrega os próximos segundos de áudio e vídeo antes de serem necessários. Isso reduz travamentos e falhas no som em computadores mais modestos ou quando a internet oscila por alguns instantes.
- **Movimentos mais suaves:** A projeção passou de 30 para 60 quadros por segundo.
- **Reuniões e playlists:** Listas com muitas mídias abrem mais rápido, respondem melhor durante a edição e usam menos memória.
- **Composições:** O antigo **Tema do discurso** agora serve para criar qualquer imagem com textos e fotos. Os modelos anteriores continuam disponíveis, e a imagem pode ser projetada, salva em PNG ou adicionada a uma reunião ou playlist.
- **Receber arquivos por Wi-Fi:** Em **Receber**, vários celulares agora podem enviar fotos, vídeos e outros arquivos para o computador ao mesmo tempo. O tamanho máximo de cada arquivo passou de 2 GB para 8 GB.
- **OBS Studio:** O painel agora mostra uma miniatura de cada cena, em vez de apenas o nome, o que ajuda a reconhecer a cena certa antes de trocar.
- **Qualidade dos vídeos do JW.org:** Em **Configurações → Mídia e arquivos**, é possível escolher a qualidade dos próximos downloads para economizar espaço ou ter uma imagem melhor.
- **Prévia em janela:** Se estava ativada, a janela usada para compartilhar a projeção abre de novo ao iniciar o Solin.
- O **[guia do usuário](https://solin.run/guide/)** foi atualizado para a nova interface.

### Corrigido

- **Câmeras IP (RTSP):** A imagem ao vivo se mantém mais próxima do tempo real, sem acumular atraso ao longo da reunião.
- **Mídias cortadas:** Ao repetir, a reprodução volta ao ponto inicial escolhido, e não ao começo do arquivo.

### Removido

- **OBS Studio:** Não é mais possível projetar a imagem do OBS recebida por DistroAV/NDI. A troca de cenas e a gravação do OBS pelo Solin continuam disponíveis.
- **Download automático ao reproduzir:** Use o botão de nuvem para baixar um item ou ative **Baixar mídias automaticamente** para preparar as reuniões com antecedência.
- **Abrir painéis ao passar o mouse:** Os painéis de cenas e do OBS agora abrem com um clique e podem ficar fixados.
- **Enquetes do Zoom:** O Solin não gera mais o relatório de assistência a partir de arquivos CSV.
