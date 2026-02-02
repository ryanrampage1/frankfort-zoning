# **Product Specification: Frankfort Zoning Monitor**

## **1\. Overview**

A specialized automation tool that monitors the Village of Frankfort, IL website for new zoning and planning documents. The system operates in two distinct phases: pre-meeting agenda summaries (TL;DRs) and post-meeting minutes analysis, using an affordable Large Language Model (LLM).

## **2\. Target Source Details**

* **Target Website:** [Village of Frankfort \- Plan Commission/Zoning Board of Appeals](https://www.frankfortil.org/government/committees_commissions/plan_commission_zoning_board/agendas_minutes.php)  
* **Meeting Frequency:** 2nd and 4th Thursdays of each month.  
* **Document Types:** Agendas, Packets (PDF), and Minutes.

## **3\. Technical Architecture**

### **A. Data Ingestion (Scraper)**

* **Logic:** A Python-based script using BeautifulSoup or Playwright.  
* **Frequency:** Runs twice weekly (e.g., Monday to catch upcoming Agendas and Friday to catch Minutes/Packets from the previous night).  
* **State Management:** Maintain a simple local database (SQLite) to track URLs already processed for both Agendas and Minutes to ensure "one-time-only" notifications.

### **B. PDF Processing**

* **Extraction:** Use PyMuPDF or pdfplumber to extract text.  
* **Context Handling:** For Agendas (Job 1), extract only the "Public Hearing" or "New Business" items. For Minutes (Job 2), extract the full discussion and voting results.

### **C. Job Logic (The Dual-Path System)**

#### **Job 1: Agenda TL;DR (Pre-Meeting)**

* **Trigger:** New "Agenda" or "Packet" link found.  
* **Objective:** Provide a high-level summary of *what is on the docket* for the next meeting.  
* **Detail Level:** Low. Bulleted list of project names, locations, and request types. No deep-dive technical specs.  
* **Notification:** "Upcoming Meeting Preview: \[List of 3-4 items\]."

#### **Job 2: Meeting Minutes Summary (Post-Meeting)**

* **Trigger:** New "Minutes" document posted (usually published weeks after the meeting).  
* **Objective:** Summarize *what actually happened*.  
* **Detail Level:** Medium-High. Capture the board's decision (Approval/Denial), key resident objections, and any conditions placed on the developer.  
* **Notification:** "Meeting Results: \[Detailed Digest\]."

### **D. AI Summarization (The "Affordable LLM" Layer)**

* **Model Recommendation:** gemini-2.5-flash.  
* **Prompt Strategy:**  
  * **For Job 1:** "Identify only the project titles and the nature of the request. Keep it under 100 words."  
  * **For Job 2:** "Identify the final vote for each item and the primary reasons for approval or concern. Format as an easily digestible digest."

### **E. Delivery**

* **Output:** Send summaries via Email (SendGrid/Mailgun) or a Slack/Discord webhook.

## **4\. Tech Stack Recommendation**

* **Language:** Python 3.10+  
* **Infrastructure:** Github Actions (Free tier for cron jobs).  
* **LLM API:** Google Gemini API.  
* **Storage:** SQLite (to track agenda\_processed and minutes\_processed separately).

## **5\. Implementation Task List (for the AI Builder)**

### **Phase 1: Dual-Path Scraper**

* ![][image1]Create a script to navigate to the Frankfort Plan Commission page.  
* ![][image1]Implement logic to distinguish between "Agenda/Packet" links and "Minutes" links.  
* ![][image1]Check SQLite to ensure the specific URL has not been processed yet.

### **Phase 2: Job-Specific Processing**

* ![][image1]**Job 1 Logic:** Extract text from the Agenda, prompt LLM for a TL;DR, and send "Preview" notification.  
* ![][image1]**Job 2 Logic:** Extract text from Minutes, prompt LLM for a "Results Digest," and send "Results" notification.

### **Phase 3: AI & Automation**

* ![][image1]Set up Gemini 2.5 Flash integration with specific prompts for "Preview" vs "Results."  
* ![][image1]Configure GitHub Actions to run the script on a schedule (e.g., Mondays and Fridays).

## **6\. Sample Prompt for the AI Developer**

"Build a Python tool for https://www.frankfortil.org/government/committees\_commissions/plan\_commission\_zoning\_board/agendas\_minutes.php.

The tool needs two jobs:

1. **Agenda Job:** When a new 'Agenda' or 'Packet' is found, send a one-time TL;DR of upcoming meeting items.  
2. **Minutes Job:** When a new 'Minutes' file is posted, generate a digest of what happened and the final votes.

Use Gemini 2.5 Flash for both. Use a SQLite database to track URLs so each document is only summarized once. Output to a Slack webhook or email."

[image1]: <data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAmEAAAAgCAYAAABabq+rAAAAYklEQVR4Xu3BMQEAAADCoPVPbQhfoAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAOA3MK8AAUiu5yYAAAAASUVORK5CYII=>