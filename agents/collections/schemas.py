from datetime import date #for calendar date handling
from decimal import Decimal #for money ex $0.30004 as it should be exacts to cents.
from enum import Enum #fixed list of allowed choices like a dropdown menu
from pydantic import BaseModel, Field #basemodel rejects wrong input data and fiels add rules like ("must be between 0 and 1")
 
#chunk 1
#creates a new D.D menu(cuz of enum) and str means each choice behaves like a string 
#all are choices in the dropdown created by the enum class. The left side is the name of the choice and the right side is the text thats saved or sent.
class ActionType(str, Enum): 
    NO_ACTION = "no_action" 
    REMINDER = "reminder" #gentle reminder 
    FIRM_REMINDER = "firm_reminder" #a strict reminder
    ESCALATION = "escalation" #pass it to manager 
    CALL_TASK = "call_task" #create a task to call the customer
    HUMAN_REVIEW = "human_review" #the checker.py part uses this if figures dont match 
 
#another dropdown menu for what the customers repy is about.
class ReplyCategory(str, Enum):
    DISPUTE = "dispute" #customer says the invoice is wrong
    PROMISE_TO_PAY = "promise_to_pay" #customer promises to pay by a certain date
    ALREADY_PAID = "already_paid" #customer says they already paid
    QUERY = "query" #general question
 
#chunk 2 
#this form describes one overdue invoice and how long its been overdue. ONLY 1 INVOICE
class InvoiceAgeing(BaseModel):
    invoice_id: str #ex INV-0001
    days_overdue: int #how many days late ex 34
    ageing_bucket: str # creates agening bukets like 0-30, 31-60, 61-90, 91+ days overdue.
    amount_outstanding: Decimal #hoe much money is still unpaid 
 
 #bigger form. Sweeps full answer for one customer 
class AccountAssessment(BaseModel):
    customer_id: str #ex CUST-0001
    as_of_date: date #real calendar date 
    invoices: list[InvoiceAgeing] #form inside a form. This is a list of all the invoices for this customer.
    total_outstanding: Decimal #total unpaid amount across all the customers invoices 
    dso_days: Decimal # tells us how long this cutsomer takes to pay on average. DSO = Days Sales Outstanding. 
    risk_score: int = Field(ge=0, le=100) #tells us how risky this customer is. 0 low 100 high and shoud be in between.
    next_action: ActionType #the chosen step from the above function 
    reason: str # why this action was chosen 
    calculation_working: str # the models step by step maths (As per brief)
    confidence: float = Field(ge=0, le=1) #how sure the model is abpout its answer. 0 low 1 high 
 #low confidence send the case to a human for review.

#chunk 3 (3rd Agent)
#what the reader sees when they read the customers reply. 
class ReplyClassification(BaseModel):
    reply_id: str #REPLY-001
    customer_id: str #ex CUST-0001,who sent it 
    category: ReplyCategory #what the reply is about
    promised_date: date | None = None #when will he pay,none if not promised to pay 
    summary: str # one line summary of the reply 
    confidence: float = Field(ge=0, le=1) # How sure the model is
 
 #the email waiting for the owners approval 
class DraftMessage(BaseModel):
    customer_id: str # who the email is going to 
    invoice_ids: list[str] #which invoices are mentioned 
    tone: str # if the tone is friendly or firm.
    subject: str #emails subject line 
    body: str #emails main content
    to_email: str # the address it goes to
    status: str = "pending_approval" #sets it to deault , only owner can change it to approved or rejected.
 
 # form about what we remember about the customer. it stops for repeating a step 
class CustomerState(BaseModel): 
    customer_id: str
    steps_taken: list[str] = [] # lists of history of steps takes for this customer.
    last_action: ActionType | None = None #the most recent action taken for this customer.
    last_action_date: date | None = None #the date of the last action 
    promise_date: date | None = None # the promised date 
    dispute_open: bool = False #deault to no dispute and if true agent should not send reminders 
 