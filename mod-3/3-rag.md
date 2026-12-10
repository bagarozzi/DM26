# Retrieval-Augmented Generation
I normali LLM apprendono dal dataset e quindi tutte le loro risposte hanno una rilevanza statistica ma non sappiamo con esattezza in che pesi è immagazzinata una certa informazione.

Ci possono poi anche essere delle allucinazioni dovute al fatto che diverse informazioni si sovrappongono nella rete. 
- Conflitto di contesto
- Conflitto di comprensione
- Conflitto di fatti: si contraddice la conoscenza vera
- Reverse lookups: invertire una domanda già nota non fa rispondere

E' infatti impossibile andare a **modificare in maniera selettiva i pesi** per aggiungere informazioni, in più **i fatti rari non sono ricordati** perché statisticamente appaiono poco ed alcune non appaiono affatto (informazioni aziendali o estremamente di nicchia).
Per finire, le informazioni che cambiano dopo il training non possono essere aggiornate e non si possono avere fonti dalle risposte degli LLM.

Con RAG la conoscenza è all'**esterno del modello**. Il modello è diviso in due parti:
- **Retriever**: sceglie i documenti più rilevanti
- **Reader**: legge i documenti e da la risposta

I modelli possono essere **più piccoli** perché non serve memorizzare i fatti ma saper fare *ragionamenti e capire il linguaggio*. Come chi lavora con le leggi, non memorizza ma consulta. 

> Ora c'è direttamente la memorizzazione dei dati tramite embedding in un database di vettori.

Il RAG strutturato usa dati strutturati come SQL o grafi, perché gli LLM sanno interrogare basi di dati strutturate. 

> SALTATO 1 LAB e 1 LEZIONE SU RAG

Il chunking può essere un problema, volendo si può generare un riassunto (*generative context*) che il modello può usare
per riferirsi a quel chunk.
Un alternativa è quella del late chunking: embeddo il documento intero e divido in chunk il risultato (rispetto a prima in cui si chunkava il documento).

Per allenare contemporaneamente sia il retriever sia il modello generativo:
- alleno il retriver al fine di trovare dei documenti utili, ma senza superivisonare; *bastano dei documenti che parlano del **dominio** per contestualizzare*
- alleno il geeratore e lo valuto alla fine
- tutta la pipeline assieme pesa molto in memoria: 8B di generatore + gradienti e attivazioni + metadati => 80GB per 8B parametri con altro spazio per il retriver

La pipeline RAG primordiale è infattibile. Quello che possiamo fare è allenare separatamente:
- genero domande e faccio fine tuning
- l'LLM lo teniamo fermo e poi usa il RAG
- è un traning da milioni di parametri

> Tenere la pipeline end-to-end è necessario: dobbiamo fare un match tra domanda e documento da recuperare. Tenere l'LLM nella pipeline di fine tuning aumenta l'accuratezza delle risposte e delle corrispondenze.

REPLUG: alleno un retriever ed aggiungo un **parametro** nella loss che quantifica *quanto è servito il documento nell'efficacia della risposta*. Così alleno meglio il modello nel fare corrispondenza. 
Questa è la stessa cosa nel tool calling agentica, devo **capire quali tool usare**.

Rewriting: se faccio i RAG è importante sapere splittare in query per avere una ricerca più accurata. Un modello di rewriting aiuta a correggere errori dell'utente ed a differenziare più richieste nella stessa frase (**PROGETTO**).

Sicopancia: il modello *segue* il proprio utente per evitare comportamenti malevoli. Far seguire l'input evita truffe, così da qualche domanda si capisce che non è una persona. Dal punto di vista del retrival è fondamentale, perché lui si fida molto dei documenti che l'utente gli sta indicando. 
E' importante far notare l'opzionalità ed il beneficio del dubbio nel loro utilizzo, aiuta col pensiero critico.


RAGAS -> framework per valutare il retrival e la generation. 

Faithfulness, sycophancy and astention: il trittico dei comportamenti sbagliati degli LLM. Un modello è faithful se segue il processo che ha portato alla risposta:
- noi ci aspettiamo che il reasoning porti alla risposta giusta e che il reasoning stesso sia corretto
- magari vogliamo imparare un processo e non la risposta giusta
- molti modelli scollegano il ragionamento che fanno dalla risposta finale

### Metodi simbolici per i RAG (Graph-RAG)
RAPTOR prende i documenti simili fatti col clustering, li riassume tramite un LLM e poi li mette nel DB. Durante il retrieval andrò verso questi riassunti e poi potrò risalire alle fonti.

GraphRAG struttura l'informazione simile a RAPTOR: 
- prendo dei documenti con delle relazioni e creo un **riassunto** di questo cluster
- i riassunti più simili vengono riassunti tutti assieme un'altra volta
- andando avanti così si crea un *albero di riassunti* 
- durante la generazione si sceglie un layer dell'albero e si generano risposte per tutti i riassunti scegliendo infine la risposta più comune

