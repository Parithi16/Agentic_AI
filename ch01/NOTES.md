1) Tried running the script with different temperature
    -- At temperature 0, the desk returned almost constant response with same vocabularies used.
    -- At temperature  1, the desk returned varying responses

        #Attempt 1 --temperature 0  
        desk ask "Write a 1-sentence tagline for Meridian Supply." --temperature 0
        Meridian Supply: Delivering reliable, high‑quality supplies right when you need them.

        [in: 103 | out: 101 | 0.59s | ~$0.000203]

        #Attempt 2
        Meridian Supply: Delivering reliable, high‑quality supplies right when you need them.

        [in: 103 | out: 101 | 0.46s | ~$0.000203]

        #Attempt 3
        desk ask "Write a 1-sentence tagline for Meridian Supply." --temperature 0
        Meridian Supply: Delivering reliable, high‑quality supplies right when you need them.
        [in: 103 | out: 101 | 0.58s | ~$0.000203]

        #Attempt 4 --temperature 1
        Meridian Supply: Delivering quality supplies you can rely on, every order, every time.

        [in: 103 | out: 148 | 0.41s | ~$0.000273]

        #Attempt 5 --temperature 1
        Meridian Supply: Your trusted source for reliable, high‑quality supplies and solutions.

        [in: 103 | out: 133 | 0.46s | ~$0.000251]


2) Tried running the below 
    desk ask "My name is Ravi"
    Hello Ravi! How can I assist you today?
    [in: 96 | out: 86 | 0.65s | ~$0.000177]

    (.venv) PS D:\ai_task\Agentic_AI\ch01> desk ask "What is my name?" 
    I’m sorry, I don’t have that information. Could you please tell me your name?
    [in: 97 | out: 101 | 0.65s | ~$0.000200]

    The agent couldn't keep track of the previous chat, therefore it can't remember the name which was given earlier


3) When a Long question is asked, it takes around ~3s to respond 


4) desk ask "What is Meridian's return window for opened items?"
        Meridian allows returns of opened items within **30 days of purchase**.

        [in: 102 | out: 117 | 0.48s | ~$0.000227]