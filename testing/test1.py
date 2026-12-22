import ollama
import museglimmer
import pyttsx3
import speech_recognition as sr

voice, ear = pyttsx3.init(), sr.Recognizer()
chat = [{"role": "system", "content": "You are Robin. Reply briefly."}]

while True:
    with sr.Microphone() as mic:
        print("Listening...")
        audio = ear.listen(mic)
    try:
        text = ear.recognize_google(audio)
    except (sr.UnknownValueError, sr.RequestError):
        continue
    if "stop" in text.lower():
        break
    chat.append({"role": "user", "content": text})
    reply = ollama.chat(model="muse-glimmer", messages=chat).message.content
    chat.append({"role": "assistant", "content": reply})
    print("You:", text, "\nRobin:", reply)
    voice.say(reply)
    voice.runAndWait()