import daemon.streaprous

app = daemon.streaprous.StreapRous()

### CHECK FOR ASYNC/SYNC FUNCTIONS!!!!!!!!!
@app.route('/login', methods=['POST'])
def login(headers, body): #check parameters
    pass

@app.route('/submit-info', methods=['POST'])
def submit_info(headers, body):
    pass

@app.route('/add-list', methods=['POST'])
def add_list(headers, body):
    pass

@app.route('/get-list', methods=['GET'])
def get_list(headers, body):
    pass


app.prepare_address("0.0.0.0", 8001) # IP, Port --> kiểm tra lại
app.run()